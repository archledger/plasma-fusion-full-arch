#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/build-set.sh with fake tools. The script is sourced with BUILD_SET_LIB=1 and its main runs as
# in build.yml's container, but pacman, makepkg, runuser, git, readelf, ldconfig, gpg, useradd, id
# and chown are fakes first in PATH. The recipes that the fake git archive hands over (pins.sh,
# stamp.sh and arch-full-pins.sh) are fakes too. Every fake appends its call to one log, so a check
# reads what ran and in what order. The fake makepkg builds real package archives (a .PKGINFO and
# files, ELF stand-ins among them), and the real bin/write-manifest.py writes set.json from them.
# Each check gets a new fixture under DIR. Needs bash, python3, bsdtar, vercmp and pacman-conf
# (archlinux:base, tests/run-shell-tests.sh).
#
#   bash tests/build-set-unit.sh [DIR]
# shellcheck source-path=SCRIPTDIR
set -euo pipefail
TOP=$(cd "$(dirname "$0")/.." && pwd)
S=${1:-$(mktemp -d)}
mkdir -p "$S"
S=$(cd "$S" && pwd)

KC=abee39ca6aa15408b5ba1de1924c5cfd2e457e11 # the kwin commit
PC=abace0c4493b52a0f9fd4667d9b4058dccc7fe23 # the Plasma Fusion commit
RC=9ab68237adc08a2e845ab874a3b7aa580deada5c # the recipes commit
OTHER=0123456789abcdef0123456789abcdef01234567
R=157
PF_FIXTURE=$TOP/tests/fixtures/PKGBUILD-0.9.1-full
PFV=$(sed -n 's/^pkgver=//p' "$PF_FIXTURE") # Plasma Fusion's version, read, never written here
RUN_URL=https://github.com/archledger/plasma-fusion-full-arch/actions/runs/20000000057
SET_PACKAGES="kwin-fusion plasma-fusion plasma-fusion-copytext plasma-fusion-decoration
plasma-fusion-full plasma-fusion-navigation plasma-fusion-quicklook plasma-fusion-settings
plasma-fusion-style"

FAILED=()
CURRENT='' # the check running
fail() { echo "  FAIL $CURRENT: $*" >&2; FAILED+=("$CURRENT"); }

# ---------------------------------------------------------------------------------------------
# The fakes. Each reads its fixture from $FAKE and logs to $FAKE/log/calls.

fake() { cat >"$F/bin/$1"; chmod 755 "$F/bin/$1"; } # NAME: the fake NAME, from stdin

fakes() {
  fake pacman <<'EOF'
#!/bin/bash
# pacman: -Q, -Qq, -Qqo and -Si answer from tables; -T prints the depends listed as unsatisfied.
echo "pacman $*" >>"$FAKE/log/calls"
row() { awk -v n="$2" '$1 == n { sub(/^[^ ]+ /, ""); print; f = 1; exit } END { exit !f }' \
  "$FAKE/$1"; }
case $1 in
  -Q) v=$(row pacman-Q "$2") || { echo "error: package '$2' was not found" >&2; exit 1; }
    echo "$2 $v" ;;
  -Qq) if [ "$2" = kwin ] && [ ! -e "$FAKE/state/kwin-removed" ]; then echo kwin; fi ;;
  -Qqo) row pacman-Qo "$2" || { echo "error: No package owns $2" >&2; exit 1; } ;;
  -Si) v=$(row pacman-Si "$2") || { echo "error: package '$2' was not found" >&2; exit 1; }
    printf 'Repository      : extra\nName            : %s\nVersion         : %s\n' "$2" "$v" ;;
  -T) shift; rc=0
    for d; do if grep -qxF -- "$d" "$FAKE/pacman-T"; then echo "$d"; rc=127; fi; done
    exit "$rc" ;;
  -Rdd) touch "$FAKE/state/kwin-removed" ;;
  -S | -Syu | -U) ;;
  *) echo "fake pacman: unexpected $*" >&2; exit 2 ;;
esac
EOF
  fake makepkg <<'EOF'
#!/bin/bash
# makepkg in a directory holding a PKGBUILD: logs who runs it, its whole argv and the recipe, and
# refuses loudly any option that skips a source check. --printsrcinfo prints the recipe's .SRCINFO
# with the source and validpgpkeys the stamp wrote; --nobuild checks the source out (knobs fail its
# ?signed check, fail it otherwise, or move its HEAD), and logs a PREPARE line when it is not told
# --noprepare: the place the real makepkg would run a prepare() (no fixture defines one, and
# nothing is run); --noextract and --nodeps build the recipe's packages from $FAKE/pkgs/<recipe>/.
set -euo pipefail
id=$(sed -n 's/^# fake-recipe: //p' PKGBUILD)
echo "makepkg user=${FAKE_USER:-root} $* [recipe=${id:-unstamped}]" >>"$FAKE/log/calls"
for a; do
  case $a in
    --skippgpcheck | --skipinteg | --skipchecksums)
      echo "makepkg REFUSED $a" >>"$FAKE/log/calls"
      echo "fake makepkg: $a skips a source check; build-set.sh must never pass it" >&2
      exit 99 ;;
  esac
done
source=$(sed -n 's/^# fake-source: //p' PKGBUILD)
case " $* " in
  *" --printsrcinfo "*)
    awk -v src="$source" -v key="$(sed -n 's/^# fake-validpgpkeys: //p' PKGBUILD)" '
      $0 == "\t@SOURCE@" {
        if (src != "") print "\tsource = " src
        if (key != "") print "\tvalidpgpkeys = " key
        next
      }
      { print }' "$FAKE/srcinfo/${id:-unstamped}" ;;
  *" --nobuild "*)
    if [ -e "$FAKE/knobs/unsigned-$id" ]; then
      echo "==> ERROR: One or more PGP signatures could not be verified!" >&2
      exit 1
    fi
    if [ -e "$FAKE/knobs/nobuild-fails-$id" ]; then
      echo "==> ERROR: Failure while downloading $source" >&2
      exit 1
    fi
    src=${source%%::*}
    mkdir -p "src/$src"
    case " $* " in
      *" --noprepare "*) ;;
      *) echo "PREPARE-WOULD-RUN [recipe=$id] before its HEAD was checked" >>"$FAKE/log/calls" ;;
    esac
    head=$(sed -n 's/^# fake-commit: //p' PKGBUILD)
    if [ -f "$FAKE/knobs/head-$id" ]; then head=$(cat "$FAKE/knobs/head-$id"); fi
    echo "$head" >"src/$src/HEAD-fake" ;;
  *" --noextract "* | *" --nodeps "*)
    ver=$(cat "$FAKE/pkgs/$id/pkgver")-$(sed -n 's/^pkgrel=//p' PKGBUILD)
    for d in "$FAKE/pkgs/$id"/*/; do
      name=$(basename "$d")
      arch=$(sed -n 's/^arch = //p' "$d/meta")
      t=$(mktemp -d)
      members=(.PKGINFO)
      if [ -d "$d/tree/usr" ]; then cp -a "$d/tree/usr" "$t/"; members+=(usr); fi
      { printf '%s\n' "pkgname = $name" "pkgbase = $id" "pkgver = $ver"; cat "$d/meta"; } \
        >"$t/.PKGINFO"
      bsdtar --zstd -cf "$PWD/$name-$ver-$arch.pkg.tar.zst" -C "$t" "${members[@]}"
      rm -rf "$t"
    done ;;
  *) echo "fake makepkg: unexpected $*" >&2; exit 2 ;;
esac
EOF
  fake runuser <<'EOF'
#!/bin/bash
# runuser -u USER -- COMMAND...: runs COMMAND as this user, with FAKE_USER=USER for the fakes.
[ "$1" = -u ] && [ "$3" = -- ] || { echo "fake runuser: expected -u USER -- COMMAND" >&2; exit 2; }
user=$2
shift 3
echo "runuser -u $user $*" >>"$FAKE/log/calls"
FAKE_USER=$user exec "$@"
EOF
  fake git <<'EOF'
#!/bin/bash
# git -C DIR archive (the recipes commit's tree), show (the Plasma Fusion commit's files) and
# rev-parse HEAD (a checkout the fake makepkg made).
echo "git user=${FAKE_USER:-root} $*" >>"$FAKE/log/calls"
dir=.
if [ "$1" = -C ]; then dir=$2; shift 2; fi
case $1 in
  archive) [ "$2" = --format=tar ] && [ "$3" = "$(cat "$FAKE/recipes-commit")" ] ||
      { echo "fatal: not a valid object name ${3-}" >&2; exit 128; }
    shift 3
    bsdtar -cf - -C "$FAKE/recipes" "$@" ;;
  show) commit=${2%%:*} path=${2#*:}
    [ "$commit" = "$(cat "$FAKE/pf-commit")" ] && [ -f "$FAKE/pf/$path" ] ||
      { echo "fatal: invalid object name '$2'" >&2; exit 128; }
    cat "$FAKE/pf/$path" ;;
  rev-parse) [ "$2" = HEAD ] && cat "$dir/HEAD-fake" ;;
  *) echo "fake git: unexpected $*" >&2; exit 2 ;;
esac
EOF
  fake readelf <<'EOF'
#!/bin/bash
# readelf -dW FILE: the NEEDED entries listed for FILE's name in $FAKE/needed.
echo "readelf $*" >>"$FAKE/log/calls"
f=$FAKE/needed/$(basename "${!#}")
if [ ! -f "$f" ]; then echo "There is no dynamic section in this file."; exit 0; fi
while read -r so; do
  printf ' 0x0000000000000001 (NEEDED)             Shared library: [%s]\n' "$so"
done <"$f"
EOF
  fake ldconfig <<'EOF'
#!/bin/bash
echo "ldconfig $*" >>"$FAKE/log/calls"
if [ "${1-}" = -p ]; then cat "$FAKE/ldconfig-p"; fi
EOF
  fake gpg <<'EOF'
#!/bin/bash
# gpg --import (stdin) and --list-keys --with-colons: the release key, or a knob's fingerprint.
echo "gpg user=${FAKE_USER:-root} $*" >>"$FAKE/log/calls"
case " $* " in
  *" --import "*) cat >/dev/null ;;
  *" --list-keys "*)
    fpr=F35053398E3C80FE20891B82C10B8492BD7F30C6
    if [ -f "$FAKE/knobs/gpg-fpr" ]; then fpr=$(cat "$FAKE/knobs/gpg-fpr"); fi
    printf 'pub:-:255:22:%s:1765400000:::-:::scESC::::::23::0:\nfpr:::::::::%s:\n' \
      "${fpr: -16}" "$fpr"
    printf 'uid:-::::1765400000::0::Wisbendji Fimerlus::::::::::0:\n' ;;
esac
EOF
  fake id <<'EOF'
#!/bin/bash
# id -u: 0 (root); id -u builder: whether the fake useradd made builder.
if [ "$*" = -u ]; then echo 0; exit 0; fi
if [ "$1" = -u ] && [ "${!#}" = builder ]; then
  [ -e "$FAKE/state/builder" ] || { echo "id: 'builder': no such user" >&2; exit 1; }
  echo 1000
  exit 0
fi
exec /usr/bin/id "$@"
EOF
  fake useradd <<'EOF'
#!/bin/bash
echo "useradd $*" >>"$FAKE/log/calls"
touch "$FAKE/state/${!#}"
EOF
  fake chown <<'EOF'
#!/bin/bash
echo "chown $*" >>"$FAKE/log/calls"
EOF
}

# The recipes commit's tree, as the fake git archive hands it over: fake pins.sh, stamp.sh and
# arch-full-pins.sh, two recipes and the real records.tsv fixture.
recipes() {
  local d=$F/recipes
  mkdir -p "$d/packaging/arch/full-repo" "$d/tools/tests/packages"
  cp "$TOP/tests/fixtures/records.tsv" "$d/packaging/arch/full-repo/records.tsv"
  printf 'pkgname=kwin-fusion\npkgver=6.8.4.pf1\npkgrel=1\n' \
    >"$d/packaging/arch/kwin-fusion.PKGBUILD"
  printf 'pkgname=plasma-fusion-full\npkgver=0\npkgrel=1\n' \
    >"$d/packaging/arch/plasma-fusion-full.PKGBUILD"
  cat >"$d/packaging/arch/full-repo/pins.sh" <<'EOF'
#!/bin/bash
# pins.sh --kwin-pkgbuild FILE --pf-pkgbuild FILE --gate FILE: the fixture's pins. As the real
# one run as root, it runs makepkg only as builder, who must exist.
set -euo pipefail
echo "pins.sh $*" >>"$FAKE/log/calls"
declare -A o=()
while [ $# -ge 2 ]; do o[$1]=$2; shift 2; done
id -u builder >/dev/null 2>&1 || { echo "pins.sh: no user builder to run makepkg" >&2; exit 2; }
for f in "${o[--kwin-pkgbuild]}" "${o[--pf-pkgbuild]}"; do
  d=$(mktemp -d)
  cp "$f" "$d/PKGBUILD"
  (cd "$d" && runuser -u builder -- makepkg --printsrcinfo >/dev/null)
  rm -rf "$d"
done
cp "${o[--gate]}" "$FAKE/log/pins-gate"
cat "$FAKE/pins.json"
EOF
  cat >"$d/packaging/arch/full-repo/stamp.sh" <<'EOF'
#!/bin/bash
# stamp.sh pkgver-of-tag TAG, or kwin-fusion|plasma-fusion|full OPTIONS IN OUT: OUT is IN with the
# pkgrel and fake- lines naming the recipe, the commit, and the source and validpgpkeys the real
# stamp writes (#commit=SHA, or #tag=TAG?signed with the release key; knobs drop ?signed or the
# key, or name another commit), written with mode 0600. Like the real one run as root, it runs
# makepkg only as builder.
set -euo pipefail
echo "stamp.sh $*" >>"$FAKE/log/calls"
cmd=$1
shift
if [ "$cmd" = pkgver-of-tag ]; then
  re='^v([0-9]+\.[0-9]+\.[0-9]+(\.[0-9]+)?)-pf([1-9][0-9]*)$'
  [[ $1 =~ $re ]] || { echo "stamp.sh: '$1' is not a fork release tag" >&2; exit 2; }
  echo "${BASH_REMATCH[1]}.pf${BASH_REMATCH[3]}"
  exit 0
fi
declare -A o=()
while [ $# -gt 2 ]; do o[$1]=$2; shift 2; done
in=$1 out=$2
id -u builder >/dev/null 2>&1 || { echo "stamp.sh: no user builder to run makepkg" >&2; exit 2; }
d=$(mktemp -d)
cp "$in" "$d/PKGBUILD"
(cd "$d" && runuser -u builder -- makepkg --printsrcinfo >/dev/null)
rm -rf "$d"
if [ "$cmd" = full ]; then cp "${o[--gate]}" "$FAKE/log/full-gate"; fi
source='' key=''
case $cmd in
  kwin-fusion) url=https://github.com/archledger/kwin.git tag=${o[--tag]} ;;
  plasma-fusion) url=https://github.com/archledger/plasma-fusion.git
    tag=v$(sed -n 's/^pkgver=//p' "$in") ;;
esac
if [ "$cmd" != full ]; then
  commit=${o[--commit]}
  other=$FAKE/knobs/stamp-other-commit-$cmd
  if [ -e "$other" ]; then commit=$(cat "$other"); fi
  if [ "${o[--from]}" = tag ]; then
    source="$cmd::git+$url#tag=$tag?signed" key=F35053398E3C80FE20891B82C10B8492BD7F30C6
    if [ -e "$FAKE/knobs/stamp-unsigned-$cmd" ]; then source=${source%\?signed}; fi
    if [ -e "$FAKE/knobs/stamp-no-validpgpkeys-$cmd" ]; then key=''; fi
  else
    source="$cmd::git+$url#commit=$commit"
  fi
fi
w=$(mktemp)
{ grep -v -e '^pkgrel=' -e '^# fake-' "$in" || true
  echo "pkgrel=${o[--pkgrel]}"
  echo "# fake-recipe: $cmd"
  echo "# fake-commit: ${o[--commit]-}"
  echo "# fake-source: $source"
  echo "# fake-validpgpkeys: $key"; } >"$w"
cp "$w" "$out"
rm -f "$w"
EOF
  cat >"$d/tools/tests/packages/arch-full-pins.sh" <<'EOF'
#!/bin/bash
# arch-full-pins.sh PKGDIR: notes what it found, with optional output changes and failure.
echo "arch-full-pins.sh $*" >>"$FAKE/log/calls"
if [ -f "$1/set.json" ]; then
  python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["signing"])' \
    "$1/set.json" >"$FAKE/log/pins-saw-signing"
fi
ls "$1" >"$FAKE/log/pins-saw-files"
if [ -f "$FAKE/knobs/pins-output-change" ]; then
  packages=("$1"/plasma-fusion-full-*.pkg.tar.zst)
  case "$(<"$FAKE/knobs/pins-output-change")" in
    package) printf 'extra bytes\n' >>"${packages[0]}" || exit 99 ;;
    manifest) printf '\n' >>"$1/set.json" || exit 99 ;;
    add-package) cp -- "${packages[0]}" "$1/extra.pkg.tar.zst" || exit 99 ;;
    remove-package) rm -- "${packages[0]}" || exit 99 ;;
  esac
fi
echo "  SKIP check_epoch_member_not_refused_inside_the_series: no member held by a conflict" \
  "has an epoch"
echo "arch-full-pins: ok (13 checks; cases skipped in" \
  "check_epoch_member_not_refused_inside_the_series)"
exit "$(cat "$FAKE/knobs/pins-exit" 2>/dev/null || echo 0)"
EOF
  chmod 755 "$d/packaging/arch/full-repo/"*.sh "$d/tools/tests/packages/arch-full-pins.sh"
}

# The Plasma Fusion commit's files that git show reads: its PKGBUILD and the login check.
pf_tree() {
  mkdir -p "$F/pf/packaging/arch" "$F/pf/tools/device/gate"
  cp "$PF_FIXTURE" "$F/pf/packaging/arch/PKGBUILD"
  printf '%s\n' '# the login check' \
    'DB_PACKAGES[pacman]="kwin plasma-workspace plasma-desktop kscreenlocker libplasma'\
' kdecoration"' \
    >"$F/pf/tools/device/gate/plasma-fusion-gate.sh"
}

# pkg RECIPE NAME ARCH [LINE...]: a package the fake makepkg builds for RECIPE, with LINEs
# ("depend = …") in its .PKGINFO.
pkg() {
  local d=$F/pkgs/$1/$2
  mkdir -p "$d/tree"
  printf '%s\n' "arch = $3" "${@:4}" >"$d/meta"
}
# elf RECIPE NAME PATH [SONAME...]: an ELF stand-in at PATH in NAME, which NEEDs each SONAME.
elf() {
  local f=$F/pkgs/$1/$2/tree/$3
  mkdir -p "$(dirname "$f")"
  printf '\177ELF stand-in for %s\n' "$3" >"$f"
  if [ $# -gt 3 ]; then printf '%s\n' "${@:4}" >"$F/needed/${3##*/}"; fi
}
# record PART LINE...: the part's built-against record in plasma-fusion-PART.
record() {
  local f=$F/pkgs/plasma-fusion/plasma-fusion-$1/tree/usr/share/plasma-fusion/built-against/$1
  mkdir -p "$(dirname "$f")"
  printf '%s\n' "${@:2}" >"$f"
}

packages() {
  local q='depend = qt6-base=6.12.1' d='depend = qt6-declarative=6.12.1' n
  mkdir -p "$F/pkgs/kwin-fusion" "$F/pkgs/plasma-fusion" "$F/pkgs/full"
  echo 6.8.4.pf1 >"$F/pkgs/kwin-fusion/pkgver"
  echo "$PFV" >"$F/pkgs/plasma-fusion/pkgver"
  echo "$PFV" >"$F/pkgs/full/pkgver"
  pkg kwin-fusion kwin-fusion x86_64 "$q" "$d" 'depend = libplasma>=6.8.0' \
    'provides = kwin=6.8.4.pf1'
  elf kwin-fusion kwin-fusion usr/bin/kwin_wayland libkwin.so.6 libQt6Core.so.6 libc.so.6
  elf kwin-fusion kwin-fusion usr/lib/libkwin.so.6.8.4 libKF6ConfigCore.so.6 libQt6Gui.so.6 \
    libc.so.6
  ln -s libkwin.so.6.8.4 "$F/pkgs/kwin-fusion/kwin-fusion/tree/usr/lib/libkwin.so.6"
  # The debug package's file needs a library nothing has: the link check must never read it.
  pkg kwin-fusion kwin-fusion-debug x86_64
  elf kwin-fusion kwin-fusion-debug usr/lib/debug/usr/bin/kwin_wayland.debug libnowhere.so.9

  pkg plasma-fusion plasma-fusion any 'depend = plasma-workspace' 'depend = kwin'
  mkdir -p "$F/pkgs/plasma-fusion/plasma-fusion/tree/usr/share/plasma-fusion/built-against"
  printf 'theme\n' >"$F/pkgs/plasma-fusion/plasma-fusion/tree/usr/share/plasma-fusion/theme"
  n="depend = plasma-fusion=$PFV"
  pkg plasma-fusion plasma-fusion-decoration x86_64 "$n" "$q" 'depend = kdecoration'
  elf plasma-fusion plasma-fusion-decoration \
    usr/lib/qt6/plugins/org.kde.kdecoration3/plasmafusion.so libkdecorations3.so.6 \
    libQt6Gui.so.6 libc.so.6
  record decoration kdecoration=6.8.4 qt=6.12.1
  pkg plasma-fusion plasma-fusion-settings x86_64 "$n" "$q" "$d"
  elf plasma-fusion plasma-fusion-settings \
    usr/lib/qt6/plugins/plasma/kcms/systemsettings/kcm_plasmafusion.so libKF6ConfigCore.so.6 \
    libQt6Qml.so.6 libc.so.6
  record settings kf=6.32.0 qt=6.12.1
  pkg plasma-fusion plasma-fusion-navigation x86_64 "$n" "$q" "$d" 'depend = kwin'
  elf plasma-fusion plasma-fusion-navigation \
    usr/lib/qt6/plugins/kwin/effects/plugins/plasmafusion_navigation.so libkwin.so.6 \
    libQt6Core.so.6 libc.so.6
  record navigation kwin=6.8.4 qt=6.12.1
  pkg plasma-fusion plasma-fusion-quicklook x86_64 "$n" "$q" 'depend = qt6-multimedia=6.12.1'
  elf plasma-fusion plasma-fusion-quicklook usr/bin/plasma-fusion-quicklook \
    libKF6KIOCore.so.6 libQt6Multimedia.so.6 libc.so.6
  record quicklook kf=6.32.0 qt=6.12.1
  # copytext links a library of its own, which no installed package has: the set provides it,
  # as an ELF file and the soname's symlink to it.
  pkg plasma-fusion plasma-fusion-copytext x86_64 "$n" "$q" 'depend = tesseract'
  elf plasma-fusion plasma-fusion-copytext usr/lib/plasma-fusion/plasma-fusion-copytext \
    libtesseract.so.5 libpfcopytext.so.1 libQt6Gui.so.6 libc.so.6
  elf plasma-fusion plasma-fusion-copytext usr/lib/plasma-fusion/libpfcopytext.so.1.0.0 libc.so.6
  ln -s libpfcopytext.so.1.0.0 \
    "$F/pkgs/plasma-fusion/plasma-fusion-copytext/tree/usr/lib/plasma-fusion/libpfcopytext.so.1"
  record copytext kf=6.32.0 qt=6.12.1
  pkg plasma-fusion plasma-fusion-style x86_64 "$n" "$q"
  elf plasma-fusion plasma-fusion-style usr/lib/qt6/plugins/styles/plasmafusion6.so \
    libQt6Widgets.so.6 libKF6ConfigCore.so.6 libc.so.6
  record style kf=6.32.0 qt=6.12.1
  pkg plasma-fusion plasma-fusion-debug x86_64
  elf plasma-fusion plasma-fusion-debug usr/lib/debug/usr/bin/plasma-fusion-quicklook.debug \
    libnowhere.so.9

  pkg full plasma-fusion-full any "depend = plasma-fusion=$PFV-$R"
  mkdir -p "$F/pkgs/full/plasma-fusion-full/tree/usr/share/plasma-fusion"
  printf 'kwin=6.8.4.pf1-%s\ntag=v6.8.4-pf1\n' "$R" \
    >"$F/pkgs/full/plasma-fusion-full/tree/usr/share/plasma-fusion/full-profile"
}

# The .SRCINFO the fake makepkg prints for each stamped recipe, and for an unstamped one.
srcinfos() {
  printf 'pkgbase = unstamped\n\tpkgver = 0\n\tpkgrel = 1\n\npkgname = unstamped\n' \
    >"$F/srcinfo/unstamped"
  cat >"$F/srcinfo/kwin-fusion" <<EOF
pkgbase = kwin-fusion
	pkgver = 6.8.4.pf1
	pkgrel = $R
	arch = x86_64
	makedepends = cmake
	depends = qt6-base=6.12.1
	depends = libplasma>=6.8.0
	depends = libplasma<6.8.80
	depends = libinput.so
	@SOURCE@

pkgname = kwin-fusion
EOF
  cat >"$F/srcinfo/plasma-fusion" <<EOF
pkgbase = plasma-fusion
	pkgver = $PFV
	pkgrel = $R
	arch = x86_64
	makedepends = kwin
	makedepends = tesseract
	@SOURCE@

pkgname = plasma-fusion
	arch = any
	depends = plasma-workspace

pkgname = plasma-fusion-decoration
	depends = plasma-fusion=$PFV
	depends = qt6-base=6.12.1

pkgname = plasma-fusion-copytext
	depends = plasma-fusion=$PFV
	depends = tesseract
EOF
  printf 'pkgbase = plasma-fusion-full\n\tpkgver = %s\n\tpkgrel = %s\n\tarch = any\n' \
    "$PFV" "$R" >"$F/srcinfo/full"
  printf '\npkgname = plasma-fusion-full\n' >>"$F/srcinfo/full"
}

# What the build root has: installed packages (pacman -Q), the repositories (pacman -Si), file
# owners (pacman -Qo), the linker cache (ldconfig -p) and the depends no package satisfies.
tables() {
  printf '%s\n' 'qt6-base 6.12.1-1' 'qt6-declarative 6.12.1-1' 'qt6-multimedia 6.12.1-1' \
    'plasma-workspace 6.8.4-1' 'kdecoration 6.8.4-1' 'kconfig 6.33.0-1' 'kio 6.32.0-1' \
    'tesseract 5.5.5-1' 'glibc 2.44+r95+ga19add984c22-1' 'kwin-fusion 6.8.4.pf1-157' \
    >"$F/pacman-Q"
  printf '%s\n' 'qt6-svg 6.12.1-1' >"$F/pacman-Si"
  printf '%s\n' '/usr/lib/libkwin.so.6 kwin-fusion' '/usr/lib/libQt6Core.so.6 qt6-base' \
    '/usr/lib/libQt6Gui.so.6 qt6-base' '/usr/lib/libQt6Widgets.so.6 qt6-base' \
    '/usr/lib/libQt6Qml.so.6 qt6-declarative' '/usr/lib/libQt6Multimedia.so.6 qt6-multimedia' \
    '/usr/lib/libc.so.6 glibc' '/usr/lib/libKF6ConfigCore.so.6 kconfig' \
    '/usr/lib/libKF6KIOCore.so.6 kio' '/usr/lib/libkdecorations3.so.6 kdecoration' \
    '/usr/lib/libtesseract.so.5 tesseract' >"$F/pacman-Qo"
  {
    echo "12 libs found in cache \`/etc/ld.so.cache'"
    # A 32-bit entry first: only the x86-64 one may resolve.
    printf '\tlibc.so.6 (libc6) => /usr/lib32/libc.so.6\n'
    while read -r path _; do
      printf '\t%s (libc6,x86-64) => %s\n' "${path##*/}" "$path"
    done <"$F/pacman-Qo"
  } >"$F/ldconfig-p"
  printf '%s\n' tesseract "plasma-fusion=$PFV" >"$F/pacman-T"
  python3 -I -c '
import json, sys
d = json.load(open(sys.argv[1]))
json.dump({"pins": d["pins"], "built_against": d["built_against"]}, open(sys.argv[2], "w"))
' "$TOP/tests/fixtures/set-157.json" "$F/pins.json"
}

declare -A A=()
# The arguments of a default build: a candidate against testing with both tags.
defaults() {
  A=([--kind]=candidate [--target]=testing [--signing]=repo [--pkgrel]=$R
    [--kwin-tag]=v6.8.4-pf1 [--kwin-commit]=$KC [--pf-commit]=$PC [--pf-tag]=v$PFV
    [--recipes-commit]=$RC [--pf-repo]=$T/pf-repo [--expect]='' [--run-url]=$RUN_URL
    [--out]=$T/out)
}

# A new fixture for the check running, in $T, its fakes' files in $F.
fixture() {
  T=$S/$CURRENT F=$S/$CURRENT/fake
  mkdir -p "$T/tmp" "$T/pf-repo" "$F"/{bin,log,state,knobs,srcinfo,needed,pkgs}
  : >"$F/log/calls"
  echo "$RC" >"$F/recipes-commit"
  echo "$PC" >"$F/pf-commit"
  fakes
  recipes
  pf_tree
  packages
  srcinfos
  tables
  printf '%s\n' '[options]' 'Architecture = auto' '' '[core]' \
    "Server = file:///nowhere/\$repo/os/\$arch" '' '[extra]' \
    "Server = file:///nowhere/\$repo/os/\$arch" >"$T/pacman.conf"
  defaults
}

# build: build-set.sh's main with A's arguments, as the container runs it; its output in
# $T/build.log. Returns its exit code.
build() {
  local -a argv=()
  local k rc=0
  for k in --kind --target --signing --pkgrel --kwin-tag --kwin-commit --pf-commit --pf-tag \
    --recipes-commit --pf-repo --expect --run-url --out; do
    if [ -n "${A[$k]+x}" ]; then argv+=("$k" "${A[$k]}"); fi
  done
  (
    export FAKE=$F TMPDIR=$T/tmp PATH=$F/bin:$PATH
    BUILD_SET_LIB=1
    # shellcheck source=../bin/build-set.sh
    . "$TOP/bin/build-set.sh"
    PACMAN_CONF=$T/pacman.conf
    main "${argv[@]}"
  ) >"$T/build.log" 2>&1 || rc=$?
  return "$rc"
}
# again: a new output directory and call log for a second build in the same fixture.
again() { rm -rf "$T/out" "$F/knobs"/*; : >"$F/log/calls"; }

# expect_exit CODE [TEXT...]: the build exits CODE, and its output has each TEXT.
expect_exit() {
  local want=$1 rc=0 t
  shift
  build || rc=$?
  if [ "$rc" != "$want" ]; then
    fail "exited $rc, not $want: $(tail -n 4 "$T/build.log" | tr '\n' ' ')"
    return 1
  fi
  for t in "$@"; do
    grep -qF -- "$t" "$T/build.log" ||
      { fail "no '$t' in: $(tail -n 4 "$T/build.log" | tr '\n' ' ')"; return 1; }
  done
}
# same FILE FILE: the two files hold the same bytes (archlinux:base has no cmp).
same() { [ "$(cat -- "$1"; echo .)" = "$(cat -- "$2"; echo .)" ]; }
calls() { grep -E -- "$1" "$F/log/calls" || true; } # ERE: the logged calls matching it
called() { grep -qE -- "$1" "$F/log/calls"; } # ERE: some logged call matches it
# The calls that read pins, stamp a recipe or run makepkg (pkgver-of-tag only reads a tag).
BUILDING='^pins\.sh |^stamp\.sh (kwin-fusion|plasma-fusion|full) |^makepkg '

line_of() { grep -n -m1 -E -- "$1" "$F/log/calls" | cut -d: -f1; } # ERE: its first call's line
# manifest KEY...: the value at KEY... in $T/out/set.json, a string as itself, else as JSON.
manifest() {
  python3 -I -c '
import json, sys
v = json.load(open(sys.argv[1]))
for k in sys.argv[2:]:
    v = v[int(k)] if isinstance(v, list) else v.get(k, "<absent>")
print(v if isinstance(v, str) else json.dumps(v, sort_keys=True))
' "$T/out/set.json" "$@"
}

# ---------------------------------------------------------------------------------------------
# The checks.

check_rejects_rebuild_against_testing() {
  A[--kind]=rebuild
  expect_exit 2 "a rebuild is built against extra, not testing" || return 0
  defaults
  A[--kind]=rebuild A[--target]=extra A[--signing]=throwaway
  expect_exit 2 "--signing throwaway is refused" || return 0
  defaults
  A[--kind]=rebuild A[--target]=extra
  unset 'A[--pf-tag]'
  expect_exit 2 "a rebuild needs both of the owner's signed tags: --pf-tag is missing" || return 0
  [ ! -s "$F/log/calls" ] || fail "it ran before refusing: $(head -n 2 "$F/log/calls")"
}

check_runs_makepkg_as_builder() {
  local n
  expect_exit 0 || return 0
  [ "$(calls '^useradd ' | wc -l)" = 1 ] || fail "useradd ran $(calls '^useradd ' | wc -l) times"
  [ "$(calls '^useradd ')" = "useradd -m builder" ] || fail "$(calls '^useradd ')"
  [ "$(line_of '^useradd ')" -lt "$(line_of '^makepkg ')" ] || fail "makepkg ran before useradd"
  # Every makepkg: pins.sh's two .SRCINFO reads, one in each of the three stamps, and the
  # .SRCINFO, sources and build of kwin-fusion and Plasma Fusion, and the metapackage's build.
  n=$(calls '^makepkg ' | wc -l)
  [ "$n" = 12 ] || fail "makepkg ran $n times, not 12: $(calls '^makepkg ' | tr '\n' ';')"
  if calls '^makepkg ' | grep -v '^makepkg user=builder '; then
    fail "makepkg ran other than through runuser -u builder"
  fi
  [ "$(calls '^runuser ' | grep -vc '^runuser -u builder ')" = 0 ] ||
    fail "runuser as another user: $(calls '^runuser ' | grep -v '^runuser -u builder ')"
  again
  expect_exit 0 || return 0
  [ -z "$(calls '^useradd ')" ] || fail "useradd ran though id -u builder succeeds"
}

check_rejects_low_pkgrel() {
  local r
  for r in 100 1 abc 101.1; do
    A[--pkgrel]=$r
    expect_exit 2 "--pkgrel $r" || return 0
  done
  A[--pkgrel]=101
  expect_exit 0 || return 0
  [ "$(manifest set)" = 101 ] || fail "set.json's set is $(manifest set)"
  [ "$(manifest packages 0 version)" = 6.8.4.pf1-101 ] || fail "$(manifest packages 0 version)"
}

check_rejects_short_commit() {
  local k
  for k in --kwin-commit --pf-commit --recipes-commit; do
    defaults
    A[$k]=${KC:0:12}
    expect_exit 2 "$k" "not a full commit" || return 0
    A[$k]=${KC^^}
    expect_exit 2 "$k" "not a full commit" || return 0
  done
  [ ! -s "$F/log/calls" ] || fail "it ran before refusing: $(head -n 2 "$F/log/calls")"
}

check_rejects_pf_tag_other_than_pkgver() {
  local -a v
  local raised
  IFS=. read -ra v <<<"$PFV"
  v[-1]=$((v[-1] + 1))
  raised=$(IFS=.; echo "${v[*]}")
  A[--pf-tag]=v$raised
  expect_exit 2 "pf tag v$raised does not name pkgver $PFV" || return 0
  [ -z "$(calls "$BUILDING")" ] || fail "it built before refusing"
  again
  A[--pf-tag]=v$PFV
  expect_exit 0 || return 0
  [ "$(manifest sources plasma_fusion tag)" = "v$PFV" ] || fail "$(manifest sources)"
}

check_repo_candidate_needs_pf_tag() {
  unset 'A[--pf-tag]'
  expect_exit 2 "--pf-tag" || return 0
  A[--pf-tag]=''
  expect_exit 2 "--pf-tag" || return 0
  [ ! -s "$F/log/calls" ] || fail "it ran before refusing a missing tag"
  A[--signing]=throwaway
  unset 'A[--pf-tag]'
  expect_exit 0 || return 0
  [ "$(manifest sources plasma_fusion tag)" = null ] || fail "$(manifest sources)"
}

check_expect_rejects_another_text_form() {
  local e
  for e in qt6-base 'qt6-svg=6.12.1 qt6-base=6.12.1' 'qt6-base=6.12.1  qt6-svg=6.12.1' \
    'qt6-base=6.12.1-2'; do
    A[--expect]=$e
    expect_exit 2 "--expect" || return 0
  done
  [ ! -s "$F/log/calls" ] || fail "it ran before refusing: $(head -n 2 "$F/log/calls")"
}

check_expect_mismatch_exits_3() {
  A[--expect]='qt6-base=6.12.2 qt6-declarative=6.12.1'
  expect_exit 3 "qt6-base is 6.12.1 in the build root, not the expected 6.12.2" \
    "the mirror is behind; the next watch retries" || return 0
  [ -z "$(calls "$BUILDING")" ] || fail "it built before refusing"
}

check_expect_ignores_arch_pkgrel() {
  sed -i 's/^qt6-base .*/qt6-base 6.12.1-3/' "$F/pacman-Q"
  A[--expect]='qt6-base=6.12.1'
  expect_exit 0
}

# A package the build root has not installed is read from its repositories (pacman -Si).
check_expect_reads_a_package_the_build_root_lacks() {
  A[--expect]='qt6-base=6.12.1 qt6-svg=6.12.1'
  expect_exit 0 || return 0
  again
  A[--expect]='qt6-base=6.12.1 qt6-svg=6.12.2'
  expect_exit 3 "qt6-svg is 6.12.1 in the build root, not the expected 6.12.2" || return 0
  again
  A[--expect]='qt6-base=6.12.1 qt6-wayland=6.12.1'
  expect_exit 3 "qt6-wayland is not in the build root's repositories" || return 0
}

check_built_head_mismatch_exits_5() {
  echo "$OTHER" >"$F/knobs/head-kwin-fusion"
  expect_exit 5 "kwin-fusion: the checkout is at $OTHER, not the requested commit $KC" ||
    return 0
  [ -z "$(calls '^makepkg .*--noextract')" ] || fail "it built the checkout anyway"
}

check_candidate_builds_from_commits_even_with_tags() {
  expect_exit 0 || return 0
  called "^stamp\.sh kwin-fusion .*--tag v6\.8\.4-pf1 --commit $KC --from commit " ||
    fail "kwin-fusion: $(calls '^stamp\.sh kwin-fusion')"
  called "^stamp\.sh plasma-fusion .*--commit $PC --from commit " ||
    fail "plasma-fusion: $(calls '^stamp\.sh plasma-fusion')"
  [ -z "$(calls '--from tag')" ] || fail "a candidate stamped --from tag"
  [ "$(manifest built_from)" = commit ] || fail "built_from $(manifest built_from)"
}

check_rebuild_builds_from_signed_tags() {
  A[--kind]=rebuild A[--target]=extra
  expect_exit 0 || return 0
  called "^stamp\.sh kwin-fusion .*--tag v6\.8\.4-pf1 --commit $KC --from tag " ||
    fail "kwin-fusion: $(calls '^stamp\.sh kwin-fusion')"
  called "^stamp\.sh plasma-fusion .*--commit $PC --from tag " ||
    fail "plasma-fusion: $(calls '^stamp\.sh plasma-fusion')"
  [ -z "$(calls '--from commit')" ] || fail "a rebuild stamped --from commit"
  [ "$(manifest kind) $(manifest built_from)" = "rebuild tag" ] ||
    fail "$(manifest kind) $(manifest built_from)"
}

# Both of the owner's tags are checked: the fork's and Plasma Fusion's.
check_rebuild_refuses_a_tag_on_another_commit() {
  A[--kind]=rebuild A[--target]=extra
  echo "$OTHER" >"$F/knobs/head-kwin-fusion"
  expect_exit 5 "tag v6.8.4-pf1 points at $OTHER, not the tested commit $KC" || return 0
  again
  A[--kind]=rebuild A[--target]=extra
  echo "$OTHER" >"$F/knobs/head-plasma-fusion"
  expect_exit 5 "tag v$PFV points at $OTHER, not the tested commit $PC" || return 0
  [ -z "$(calls '^makepkg .*--noextract' | sed -n 2p)" ] || fail "it built Plasma Fusion anyway"
}

check_rebuild_refuses_an_unsigned_tag() {
  local id
  for id in kwin-fusion plasma-fusion; do
    again
    A[--kind]=rebuild A[--target]=extra
    touch "$F/knobs/unsigned-$id"
    expect_exit 5 "$id: makepkg's ?signed check failed" || return 0
  done
  # The fingerprint the key file must have, as the keyring builder's makepkg reads shows it.
  again
  echo 0123456789ABCDEF0123456789ABCDEF01234567 >"$F/knobs/gpg-fpr"
  expect_exit 5 "not the release key F35053398E3C80FE20891B82C10B8492BD7F30C6" || return 0
  [ -z "$(calls '^makepkg .*--nobuild')" ] || fail "it fetched sources with another key"
  again
  expect_exit 0 || return 0
  called '^gpg user=builder .*--import' || fail "the key was not imported for builder"
}

check_unpinned_qt_link_exits_6() {
  sed -i '/^depend = qt6-base=/d' "$F/pkgs/plasma-fusion/plasma-fusion-decoration/meta"
  expect_exit 6 "plasma-fusion-decoration" "libQt6Gui.so.6" "qt6-base"
}

check_linked_versions_reach_the_manifest() {
  expect_exit 0 || return 0
  [ "$(manifest linked kconfig)" = 6.33.0 ] || fail "linked.kconfig is $(manifest linked kconfig)"
  [ "$(manifest linked kwin-fusion)" = "<absent>" ] || fail "kwin-fusion is in linked"
  [ "$(manifest linked glibc)" = 2.44+r95+ga19add984c22 ] || fail "$(manifest linked glibc)"
  [ "$(manifest linked)" = '{"glibc": "2.44+r95+ga19add984c22", "kconfig": "6.33.0",'\
' "kdecoration": "6.8.4", "kio": "6.32.0", "qt6-base": "6.12.1", "qt6-declarative": "6.12.1",'\
' "qt6-multimedia": "6.12.1", "tesseract": "5.5.5"}' ] || fail "linked: $(manifest linked)"
}

check_unresolved_needed_exits_6() {
  # copytext's own library resolves nowhere in the build root, but the set provides it.
  expect_exit 0 || return 0
  again
  echo libnowhere.so.1 >>"$F/needed/plasmafusion6.so"
  expect_exit 6 "plasma-fusion-style" "libnowhere.so.1" || return 0
}

check_navigation_record_mismatch_exits_4() {
  record navigation kwin=6.8.3 qt=6.12.1
  expect_exit 4 "the navigation part was built against kwin 6.8.3, not kwin-fusion's 6.8.4"
}

check_unlisted_record_key_exits_4() {
  record decoration kdecoration=6.8.4 qt=6.12.1 foo=1
  expect_exit 4 "the decoration part records foo=1" "records.tsv"
}

check_records_reach_the_manifest() {
  expect_exit 0 || return 0
  [ "$(manifest records decoration kdecoration)" = 6.8.4 ] ||
    fail "records.decoration.kdecoration is $(manifest records decoration kdecoration)"
  [ "$(manifest records navigation)" = '{"kwin": "6.8.4", "qt": "6.12.1"}' ] ||
    fail "records.navigation is $(manifest records navigation)"
}

check_debug_packages_excluded() {
  local names
  expect_exit 0 || return 0
  [ -z "$(cd "$T/out" && ls -- *-debug-* 2>/dev/null)" ] || fail "a debug package in out/"
  [ -f "$T/out/debug/kwin-fusion-debug-6.8.4.pf1-$R-x86_64.pkg.tar.zst" ] &&
    [ -f "$T/out/debug/plasma-fusion-debug-$PFV-$R-x86_64.pkg.tar.zst" ] ||
    fail "out/debug/ has $(cd "$T/out/debug" 2>/dev/null && echo -- *)"
  names=$(python3 -I -c 'import json, sys
print("\n".join(sorted(p["name"] for p in json.load(open(sys.argv[1]))["packages"])))' \
    "$T/out/set.json")
  [ "$names" = "$(tr ' ' '\n' <<<"$SET_PACKAGES" | sed '/^$/d')" ] || fail "packages: $names"
  ! grep -q -- '-debug-' "$F/log/pins-saw-files" || fail "arch-full-pins.sh saw a debug package"
  [ -z "$(calls '^readelf .*\.debug$')" ] || fail "the link check read a debug file"
  [ -z "$(calls '^pacman -U .*-debug-')" ] || fail "a debug package was installed"
}

check_manifest_written_before_the_pins_check() {
  local s
  for s in repo throwaway; do
    again
    A[--signing]=$s
    expect_exit 0 || return 0
    [ "$(cat "$F/log/pins-saw-signing" 2>/dev/null)" = "$s" ] ||
      fail "arch-full-pins.sh found no set.json with signing $s"
    called "^arch-full-pins\.sh $T/out\$" || fail "$(calls '^arch-full-pins')"
  done
}

# The pins check's output, its SKIP lines included, stays in out/pins-check.log (build.yml puts
# the SKIP lines in the job summary), and its failure fails the build.
check_pins_check_output_kept() {
  expect_exit 0 || return 0
  grep -q '^  SKIP check_epoch_member_not_refused_inside_the_series: ' "$T/out/pins-check.log" ||
    fail "pins-check.log: $(cat "$T/out/pins-check.log" 2>/dev/null)"
  again
  echo 1 >"$F/knobs/pins-exit"
  expect_exit 1 "arch-full-pins.sh" "exit 1" || return 0
}

check_pins_cannot_change_package_bytes() {
  echo package >"$F/knobs/pins-output-change"
  expect_exit 1 "arch-full-pins.sh changed the set"
}

check_pins_cannot_change_the_manifest() {
  echo manifest >"$F/knobs/pins-output-change"
  expect_exit 1 "arch-full-pins.sh changed the set"
}

check_pins_cannot_add_a_package() {
  echo add-package >"$F/knobs/pins-output-change"
  expect_exit 1 "arch-full-pins.sh changed the set"
}

check_pins_cannot_remove_a_package() {
  echo remove-package >"$F/knobs/pins-output-change"
  expect_exit 1 "arch-full-pins.sh changed the set"
}

# stamp.sh full gets this set's kwin-fusion (pkgver-of-tag of the kwin tag, at pkgrel R), and
# pins.sh and stamp.sh full read the login check of the Plasma Fusion commit.
check_metapackage_stamped_with_this_sets_kwin() {
  local line
  expect_exit 0 || return 0
  line=$(calls '^stamp\.sh full ')
  [[ $line == *" --kwin 6.8.4.pf1-$R --kwin-tag v6.8.4-pf1 --recipes $RC --pkgrel $R "* ]] ||
    fail "stamp.sh full: $line"
  same "$F/log/pins-gate" "$F/pf/tools/device/gate/plasma-fusion-gate.sh" ||
    fail "pins.sh read another login check"
  same "$F/log/full-gate" "$F/pf/tools/device/gate/plasma-fusion-gate.sh" ||
    fail "stamp.sh full read another login check"
  [[ $line == *" --gate $(sed -n 's/^pins\.sh .*--gate \([^ ]*\).*/\1/p' "$F/log/calls") "* ]] ||
    fail "pins.sh and stamp.sh full read different --gate files"
}

check_kwin_fusion_replaces_kwin_before_plasma_fusion_builds() {
  local rdd u pf
  expect_exit 0 || return 0
  rdd=$(line_of '^pacman -Rdd --noconfirm kwin$')
  u=$(line_of "^pacman -U --noconfirm .*/kwin-fusion-6\.8\.4\.pf1-$R-x86_64\.pkg\.tar\.zst\$")
  pf=$(line_of '^stamp\.sh plasma-fusion ')
  [ -n "$rdd" ] && [ -n "$u" ] && [ -n "$pf" ] && [ "$rdd" -lt "$u" ] && [ "$u" -lt "$pf" ] ||
    fail "pacman -Rdd kwin at ${rdd:-none}, -U kwin-fusion at ${u:-none}, stamp at ${pf:-none}"
}

# Root installs what the stamped recipes depend on and the build root lacks (pacman -T), but never
# a package of the set itself (plasma-fusion=<pkgver>, which the split packages depend on).
check_installs_missing_depends_but_not_the_sets_own() {
  expect_exit 0 || return 0
  called '^pacman -S --needed --noconfirm .*\btesseract\b' ||
    fail "tesseract was not installed: $(calls '^pacman -S ')"
  [ -z "$(calls '^pacman -S .*plasma-fusion')" ] || fail "$(calls '^pacman -S .*plasma-fusion')"
}

check_built_against_moved_exits_3() {
  sed -i 's/^kdecoration .*/kdecoration 6.8.5-1/' "$F/pacman-Q"
  expect_exit 3 "kdecoration is 6.8.5 in the build root, but the set's pins read 6.8.4" \
    "the next watch retries"
}

check_enables_the_targets_repositories() {
  local got
  expect_exit 0 || return 0
  got=$(pacman-conf -c "$T/pacman.conf" --repo-list | paste -sd ' ')
  [ "$got" = "core-testing core extra-testing extra" ] || fail "testing: $got"
  [ "$(line_of '^pacman -Syu ')" -lt "$(line_of '^pins\.sh ')" ] ||
    fail "pins.sh read the repositories before pacman -Syu"
  [ -n "$(calls '^pacman -Syu --noconfirm --needed git$')" ] || fail "$(calls '^pacman -Syu')"
}

# No makepkg call, the stamps' included, skips a source check: the fake makepkg refuses
# --skippgpcheck, --skipinteg and --skipchecksums, and logs its whole argv.
check_makepkg_never_skips_source_checks() {
  local kind
  for kind in candidate rebuild; do
    again
    A[--kind]=$kind A[--target]=extra
    expect_exit 0 || return 0
    [ "$(calls '^makepkg ' | wc -l)" -gt 0 ] || fail "$kind: makepkg never ran"
    ! called '^makepkg .*(--skippgpcheck|--skipinteg|--skipchecksums)' ||
      fail "$kind: $(calls '^makepkg .*--skip')"
  done
}

# Before makepkg fetches anything, the stamped .SRCINFO must name the requested source: for a
# rebuild the owner's tag with ?signed and the release key as validpgpkeys, for a candidate the
# requested commit.
check_stamped_source_is_the_requested_one() {
  local id tag n
  for id in kwin-fusion plasma-fusion; do
    tag=v6.8.4-pf1
    if [ "$id" = plasma-fusion ]; then tag=v$PFV; fi
    again
    A[--kind]=rebuild A[--target]=extra
    touch "$F/knobs/stamp-unsigned-$id"
    expect_exit 5 "$id: the stamped source" "#tag=$tag?signed" || return 0
    # kwin-fusion is built before Plasma Fusion: only its sources may have been fetched.
    n=$(calls '^makepkg .*--nobuild' | wc -l)
    [ "$n" = "$([ "$id" = kwin-fusion ] && echo 0 || echo 1)" ] ||
      fail "$id: makepkg fetched the sources of a stamp without ?signed ($n --nobuild calls)"
  done
  again
  A[--kind]=rebuild A[--target]=extra
  touch "$F/knobs/stamp-no-validpgpkeys-kwin-fusion"
  expect_exit 5 "kwin-fusion: the stamped recipe's validpgpkeys" \
    "not F35053398E3C80FE20891B82C10B8492BD7F30C6" || return 0
  ! called '^makepkg .*--nobuild' || fail "makepkg fetched the sources without validpgpkeys"
  again
  defaults
  echo "$OTHER" >"$F/knobs/stamp-other-commit-kwin-fusion"
  expect_exit 5 "kwin-fusion: the stamped source" "#commit=$KC" || return 0
  ! called '^makepkg .*--nobuild' || fail "makepkg fetched another commit's sources"
}

# A NEEDED library that the linker cache resolves to a file no package owns.
check_needed_owned_by_no_package_exits_6() {
  echo liborphan.so.1 >>"$F/needed/plasmafusion6.so"
  printf '\tliborphan.so.1 (libc6,x86-64) => /usr/lib/liborphan.so.1\n' >>"$F/ldconfig-p"
  expect_exit 6 "plasma-fusion-style" "liborphan.so.1" "/usr/lib/liborphan.so.1" \
    "which no package owns"
}

# Only the set's own ELF files (or a symlink of the set to one) provide a NEEDED library the
# linker cache lacks, not any file of the set with that name.
check_unresolved_needed_needs_an_elf_of_the_set() {
  local d=$F/pkgs/plasma-fusion/plasma-fusion-copytext/tree/usr/share/plasma-fusion
  mkdir -p "$d"
  printf 'not a library\n' >"$d/libghost.so.1"
  echo libghost.so.1 >>"$F/needed/plasma-fusion-copytext"
  expect_exit 6 "plasma-fusion-copytext" "libghost.so.1" || return 0
}

# makepkg's first call for each recipe downloads, verifies (?signed included) and extracts with
# --noprepare, so no prepare() could run before the checkout's HEAD is checked; the build
# (--noextract) comes only after that check.
check_sources_fetched_without_prepare_before_the_head_check() {
  local kind id fetch head build
  for kind in candidate rebuild; do
    again
    A[--kind]=$kind A[--target]=extra
    expect_exit 0 || return 0
    [ "$(calls '^makepkg .*--nobuild' | wc -l)" = 2 ] ||
      fail "$kind: $(calls '^makepkg .*--nobuild' | wc -l) --nobuild calls, not 2"
    [ "$(calls '^makepkg .*--nobuild' | grep -vc -- ' --noprepare ')" = 0 ] ||
      fail "$kind: --nobuild without --noprepare: $(calls '^makepkg .*--nobuild')"
    ! called '^PREPARE-WOULD-RUN ' || fail "$kind: $(calls '^PREPARE-WOULD-RUN ')"
    for id in kwin-fusion plasma-fusion; do
      fetch=$(line_of "^makepkg user=builder .*--nobuild.* \\[recipe=$id\\]$")
      head=$(line_of "^git user=builder -C .*/src/$id rev-parse HEAD$")
      build=$(line_of "^makepkg user=builder .*--noextract.* \\[recipe=$id\\]$")
      [ -n "$fetch" ] && [ -n "$head" ] && [ -n "$build" ] && [ "$fetch" -lt "$head" ] &&
        [ "$head" -lt "$build" ] || fail "$kind $id: fetch at line ${fetch:-none}, HEAD check" \
        "at ${head:-none}, build at ${build:-none}"
    done
  done
}

# makepkg --nobuild failing other than in its signature check is named as makepkg's failure.
check_nobuild_failure_names_makepkg() {
  touch "$F/knobs/nobuild-fails-kwin-fusion"
  expect_exit 1 "kwin-fusion: makepkg --nobuild failed (exit 1;" || return 0
  ! grep -q "?signed check failed" "$T/build.log" ||
    fail "a download failure reported as a signature failure"
}

CHECKS=(
  check_rejects_rebuild_against_testing
  check_runs_makepkg_as_builder
  check_rejects_low_pkgrel
  check_rejects_short_commit
  check_rejects_pf_tag_other_than_pkgver
  check_repo_candidate_needs_pf_tag
  check_expect_rejects_another_text_form
  check_expect_mismatch_exits_3
  check_expect_ignores_arch_pkgrel
  check_expect_reads_a_package_the_build_root_lacks
  check_built_head_mismatch_exits_5
  check_candidate_builds_from_commits_even_with_tags
  check_rebuild_builds_from_signed_tags
  check_rebuild_refuses_a_tag_on_another_commit
  check_rebuild_refuses_an_unsigned_tag
  check_unpinned_qt_link_exits_6
  check_linked_versions_reach_the_manifest
  check_unresolved_needed_exits_6
  check_navigation_record_mismatch_exits_4
  check_unlisted_record_key_exits_4
  check_records_reach_the_manifest
  check_debug_packages_excluded
  check_manifest_written_before_the_pins_check
  check_pins_check_output_kept
  check_pins_cannot_change_package_bytes
  check_pins_cannot_change_the_manifest
  check_pins_cannot_add_a_package
  check_pins_cannot_remove_a_package
  check_metapackage_stamped_with_this_sets_kwin
  check_kwin_fusion_replaces_kwin_before_plasma_fusion_builds
  check_installs_missing_depends_but_not_the_sets_own
  check_built_against_moved_exits_3
  check_enables_the_targets_repositories
  check_makepkg_never_skips_source_checks
  check_stamped_source_is_the_requested_one
  check_needed_owned_by_no_package_exits_6
  check_unresolved_needed_needs_an_elf_of_the_set
  check_nobuild_failure_names_makepkg
  check_sources_fetched_without_prepare_before_the_head_check
)
for c in "${CHECKS[@]}"; do
  CURRENT=$c before=${#FAILED[@]}
  fixture
  "$c" || true # a check reports through fail; its status is not the verdict
  if [ "${#FAILED[@]}" = "$before" ]; then echo "  PASS $c"; fi
done
mapfile -t FAILED < <(printf '%s\n' "${FAILED[@]}" | sed '/^$/d' | sort -u)
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "build-set-unit: ${#FAILED[@]} failed: ${FAILED[*]}" >&2
  exit 1
fi
echo "build-set-unit: ok (${#CHECKS[@]} checks)"
