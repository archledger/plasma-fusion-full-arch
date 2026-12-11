#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Enables a build target's Arch repositories in a pacman.conf, in the Arch wiki's order: each
# testing repository above its stable one, and kde-unstable above them all.
#
#   bin/repos.sh TARGET CONF
#
#   extra         core extra
#   testing       core-testing core extra-testing extra
#   kde-unstable  kde-unstable core-testing core extra-testing extra
#
# CONF keeps what comes before its first repository and every [options] section (the archlinux
# images append a second one, of NoExtract lines). Every repository section is replaced by the
# target's, each with the Include and Server lines of CONF's [core] section, as written and in
# their order, so the mirrors stay CONF's own: Arch's mirrors serve every repository at
# $repo/os/$arch. [core]'s other directives (a Usage, its own SigLevel) belong to that one
# repository and are not copied: the new sections take pacman's defaults and [options]' SigLevel.
# The file is rewritten in place, so its mode and owner stay, and running it again with another
# target gives that target's list. It exits 2, leaving CONF as it was, for an unknown target, a
# CONF without [core], or a [core] without an Include or Server line.
set -euo pipefail

die() { echo "repos.sh: $*" >&2; exit 2; }
[ $# = 2 ] || die "usage: repos.sh extra|testing|kde-unstable CONF"
case $1 in
  extra) repos=(core extra) ;;
  testing) repos=(core-testing core extra-testing extra) ;;
  kde-unstable) repos=(kde-unstable core-testing core extra-testing extra) ;;
  *) die "unknown target '$1' (extra, testing or kde-unstable)" ;;
esac
conf=$2
[ -f "$conf" ] || die "no file $conf"

# sections NAME: for options, every line outside the repository sections, headers and comments
# included; for a repository, its Include and Server lines (its mirrors), as written.
sections() {
  awk -v want="$1" '
    /^[ \t]*\[[^]]*\][ \t]*$/ { sec = $0; gsub(/^[ \t]*\[|\][ \t]*$/, "", sec) }
    want == "options" && (sec == "" || sec == "options") { print; next }
    want != "options" && sec == want && /^[ \t]*(Include|Server)[ \t]*=/ { print }' "$conf"
}
grep -qE '^[[:space:]]*\[core\][[:space:]]*$' "$conf" ||
  die "$conf has no [core] section to take the mirrors from"
body=$(sections core)
[ -n "$body" ] ||
  die "$conf's [core] section has no Include or Server line to take the mirrors from"
text=$(sections options)
for r in "${repos[@]}"; do text+=$'\n\n'"[$r]"$'\n'"$body"; done
printf '%s\n' "$text" >"$conf"
