# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=bash
#
# The throwaway pacman that bin/resolve.sh and bin/arch-versions.sh ask Arch with. Sourcing this
# file only defines the probe_* functions below. A function that fails says why on stderr and
# exits 3, the probes' status for anything but an answer.
#
# The root, its databases, cache, log, keyring and hooks all live in one temporary directory,
# and pacman runs with its own pacman.conf there (--config): never the system's configuration,
# databases or keyring. The configuration is written from scratch: [options] (Architecture
# auto, Arch's default SigLevel = Required DatabaseOptional, under which Arch's unsigned
# databases sync with an empty keyring) and the target's Arch repositories from bin/repos.sh,
# each at SERVER_ROOT/$repo/os/$arch. pacman -Sy needs root (pacman refuses a sync to anyone
# else), so the probes run as root, in a container.

# probe_fail MESSAGE: says MESSAGE as the running script and exits 3.
probe_fail() {
  echo "${0##*/}: $*" >&2
  exit 3
}

# probe_name_ok NAME: NAME is a package name as pacman writes one (arch_repo/versions.py NAME).
probe_name_ok() { [[ $1 =~ ^[A-Za-z0-9@_+][A-Za-z0-9@._+-]*$ ]]; }

# probe_url_ok URL: URL is https:// or file:// and safe on a pacman.conf line: no whitespace or
# control character (a newline would add a directive), and no "#", a fragment that would cut
# off the path pacman appends.
probe_url_ok() { [[ $1 =~ ^(https|file)://[^[:space:][:cntrl:]#]+$ ]]; }

# probe_target_ok TARGET: TARGET is a build target bin/repos.sh knows.
probe_target_ok() { [[ $1 =~ ^(extra|testing|kde-unstable)$ ]]; }

# probe_setup DIR TARGET SERVER_ROOT: DIR/pacman.conf, a throwaway pacman with TARGET's Arch
# repositories at SERVER_ROOT. DIR is a new empty directory.
probe_setup() {
  local dir=$1 target=$2 root=$3
  probe_target_ok "$target" ||
    probe_fail "unknown target '$target' (extra, testing or kde-unstable)"
  probe_url_ok "$root" || probe_fail "the server root '$root' is not an https:// or file:// URL"
  [[ ! $dir =~ [[:space:][:cntrl:]#] ]] || probe_fail "the temporary directory '$dir' is unusable"
  mkdir "$dir/root" "$dir/db" "$dir/cache" "$dir/gnupg" "$dir/hooks" ||
    probe_fail "cannot create the throwaway root in $dir"
  # shellcheck disable=SC2016 # $repo and $arch are pacman's, written literally
  printf '%s\n' '[options]' "RootDir = $dir/root/" "DBPath = $dir/db/" \
    "CacheDir = $dir/cache/" "LogFile = $dir/pacman.log" "GPGDir = $dir/gnupg/" \
    "HookDir = $dir/hooks/" 'Architecture = auto' 'SigLevel = Required DatabaseOptional' '' \
    '[core]' "Server = ${root%/}"'/$repo/os/$arch' >"$dir/pacman.conf" ||
    probe_fail "cannot write $dir/pacman.conf"
  bash "$(dirname "${BASH_SOURCE[0]}")/../bin/repos.sh" "$target" "$dir/pacman.conf" ||
    probe_fail "bin/repos.sh $target failed"
}

# probe_pacman CONF ARGS...: pacman with CONF, in the C locale (its messages are parsed), without
# colour, progress bars or questions.
probe_pacman() {
  local conf=$1
  shift
  LC_ALL=C pacman --config "$conf" --noconfirm --color never --noprogressbar "$@"
}

# probe_require_root: the probe runs as root, since pacman -Sy refuses anyone else.
probe_require_root() {
  [ "$EUID" = 0 ] || probe_fail "pacman -Sy needs root: run the probe as root, in a container"
}

# probe_sync CONF: pacman -Sy.
probe_sync() {
  local rc=0
  probe_pacman "$1" -Sy >/dev/null 2>"$1.sync-err" || rc=$?
  [ "$rc" = 0 ] || probe_fail "pacman -Sy failed (exit $rc): $(cat "$1.sync-err")"
}
