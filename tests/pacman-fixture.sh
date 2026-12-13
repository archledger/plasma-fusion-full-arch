# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=bash
#
# Tiny real pacman repositories for the probes' tests (tests/resolve-unit.sh and
# tests/arch-versions-unit.sh): metadata-only packages, each a .PKGINFO and nothing else, added
# with repo-add and served from file:// URLs, so the real pacman reads and resolves them offline.
# Sourcing this file only defines the fixture_* functions below.

# fixture_pkg DIR NAME VERSION [KEY=VALUE...]: DIR/NAME-VERSION-any.pkg.tar.zst, holding only a
# .PKGINFO for NAME at VERSION (arch any), with a "KEY = VALUE" line for each KEY=VALUE (depend,
# provides, conflict, group). VALUE is everything after the first "=".
fixture_pkg() {
  local dir=$1 name=$2 version=$3 kv tmp
  shift 3
  tmp=$(mktemp -d)
  {
    printf '%s\n' "pkgname = $name" "pkgbase = $name" "pkgver = $version" \
      "pkgdesc = probe fixture" "builddate = 1" "packager = fixture" "size = 0" "arch = any"
    for kv in "$@"; do printf '%s = %s\n' "${kv%%=*}" "${kv#*=}"; done
  } >"$tmp/.PKGINFO"
  mkdir -p "$dir"
  bsdtar -C "$tmp" --zstd -cf "$dir/$name-$version-any.pkg.tar.zst" .PKGINFO
  rm -rf "$tmp"
}

# fixture_db DIR NAME: the database DIR/NAME.db (repo-add's NAME.db.tar.gz and its links) of
# every package in DIR, empty when DIR has none.
fixture_db() {
  local pkgs=()
  mkdir -p "$1"
  shopt -s nullglob
  pkgs=("$1"/*.pkg.tar.zst)
  shopt -u nullglob
  if [ "${#pkgs[@]}" -gt 0 ]; then
    repo-add -q "$1/$2.db.tar.gz" "${pkgs[@]}"
  else
    repo-add -q "$1/$2.db.tar.gz" 2>/dev/null # it warns that it creates an empty database
  fi
}

# fixture_dir MIRROR REPO: where a mirror rooted at MIRROR serves Arch's REPO, REPO/os/<machine>,
# as pacman expands $repo/os/$arch with Architecture = auto.
fixture_dir() { echo "$1/$2/os/$(uname -m)"; }

# fixture_mirror MIRROR: a database for each Arch repository a build target can enable
# (bin/repos.sh), from the packages already placed under MIRROR.
fixture_mirror() {
  local r
  for r in core extra core-testing extra-testing kde-unstable; do
    fixture_db "$(fixture_dir "$1" "$r")" "$r"
  done
}
