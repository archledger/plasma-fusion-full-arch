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
# target's, each with the lines of CONF's [core] section (its Include or Server lines), so the
# mirrors stay CONF's own: Arch's mirrors serve every repository at $repo/os/$arch.
# The file is rewritten in place, so its mode and owner stay, and running it again with another
# target gives that target's list. It exits 2 for an unknown target or a CONF without [core].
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
# included; for a repository, the lines of its section without the header, comments and blanks.
sections() {
  awk -v want="$1" '
    /^[ \t]*\[[^]]*\][ \t]*$/ { sec = $0; gsub(/^[ \t]*\[|\][ \t]*$/, "", sec) }
    want == "options" && (sec == "" || sec == "options") { print; next }
    want != "options" && sec == want && !/^[ \t]*(\[|#|$)/ { print }' "$conf"
}
body=$(sections core)
[ -n "$body" ] || die "$conf has no [core] section to take the mirrors from"
text=$(sections options)
for r in "${repos[@]}"; do text+=$'\n\n'"[$r]"$'\n'"$body"; done
printf '%s\n' "$text" >"$conf"
