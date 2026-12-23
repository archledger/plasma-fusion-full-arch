#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/publish-live.sh offline: a fake gh keeps the releases in $GH_STATE, a fake curl serves
# releases/latest/download/set.json from that state, and the keys are disposable ones in a
# temporary GNUPGHOME. Both fakes must be the resolved executables before every run.
set -euo pipefail
work=$(cd "$1" && pwd)
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
export GH_CONFIG_DIR=$work/gh-config GH_STATE=$work/state GH_LOG=$work/gh.log
export CURL_LOG=$work/curl.log PUBLISH_LIVE_INTERVAL=0
mkdir "$work/fake" "$GH_STATE"
export PATH="$work/fake:$PATH"
db=plasma-fusion-full
key=plasma-fusion-full-arch.asc

cat >"$work/fake/gh" <<'FAKE'
#!/usr/bin/env python3
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["GH_STATE"])
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
api = "repos/example/arch/releases"


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


# gh may see the GitHub token it authenticates with, and no other credential.
secrets = [n for n in os.environ if re.search(r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY",
                                              n, re.IGNORECASE)
           and n not in ("GH_TOKEN", "GITHUB_TOKEN")]
if secrets:
    fail(f"fake gh: credentials in the environment: {sorted(secrets)}")
if os.getenv("FAKE_GH_AUTH") and (os.getenv("GH_TOKEN"), os.getenv("GITHUB_TOKEN")) != (
        "test-gh", "test-github"):
    fail("fake gh: the GitHub token did not reach gh")


def releases():
    found = [json.loads(p.read_text()) for p in (state / "releases").glob("*.json")]
    return sorted(found, key=lambda r: (r["created_at"], r["id"]), reverse=True)


def save(release):
    (state / "releases").mkdir(exist_ok=True)
    (state / "releases" / f"{release['id']}.json").write_text(json.dumps(release))


def asset_id(release_id, name):
    return int(hashlib.sha256(f"{release_id}/{name}".encode()).hexdigest()[:12], 16) + 1


def assets(release):
    folder = state / "assets" / str(release["id"])
    out = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        starter = (state / "starters" / str(release["id"]) / path.name).exists()
        data = path.read_bytes()
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if starter or (release["draft"] and os.getenv("NO_DRAFT_DIGEST")):
            digest = None
        out.append(dict(id=asset_id(release["id"], path.name), name=path.name, size=len(data),
                        digest=digest, state="starter" if starter else "uploaded"))
    if duplicate := os.getenv("DUPLICATE_ASSET"):
        out.extend(dict(a, id=a["id"] + 1) for a in list(out) if a["name"] == duplicate)
    return out


def paged(items):
    size = 2  # GitHub pages at 100; small pages exercise --paginate --slurp.
    print(json.dumps([items[i:i + size] for i in range(0, len(items), size)] or [[]]))


def by_tag(tag):
    # gh looks a tag up as a published release and as a draft at once and takes either.
    found = [r for r in releases() if r["tag_name"] == tag]
    if len(found) != 1:
        fail(f"fake gh: {len(found)} releases have tag {tag}; gh would pick one")
    return found[0]


def latest_id():
    path = state / "latest"
    return int(path.read_text()) if path.exists() else None


def clock():
    path = state / "clock"
    tick = int(path.read_text()) + 1 if path.exists() else 1
    path.write_text(str(tick))
    return f"2026-12-20T{tick // 3600:02d}:{tick // 60 % 60:02d}:{tick % 60:02d}Z"


if args[:1] == ["api"]:
    endpoint, rest = args[1], args[2:]
    if endpoint == f"{api}?per_page=100":
        assert rest == ["--paginate", "--slurp"], args
        when = os.getenv("LIST_FAIL")
        if when == "always" or (when == "after-edit" and (state / "edited").exists()):
            fail("gh: Server Error (HTTP 500)")
        listing = releases()
        # A successful create can precede visibility in the paginated release list.
        hidden = state / "hidden"
        if hidden.exists():
            number, left = json.loads(hidden.read_text())
            if left:
                listing = [r for r in listing if r["id"] != number]
                hidden.write_text(json.dumps([number, left - 1]))
        paged(listing)
    elif endpoint == f"{api}/latest":
        assert not rest, args
        if status := os.getenv("LATEST_STATUS"):
            fail(f"gh: simulated failure (HTTP {status})")
        if os.getenv("LATEST_FAIL") == "after-edit" and (state / "edited").exists():
            fail("gh: Bad Gateway (HTTP 502)")
        if latest_id() is None:
            fail("gh: Not Found (HTTP 404)")
        print(json.dumps(next(r for r in releases() if r["id"] == latest_id())))
    elif endpoint.startswith(f"{api}/assets/"):
        assert rest == ["-H", "Accept: application/octet-stream"], args
        wanted = int(endpoint.rsplit("/", 1)[1])
        for release in releases():
            for asset in assets(release):
                if asset["id"] == wanted:
                    assert asset["state"] == "uploaded", f"read of incomplete {asset['name']}"
                    path = state / "assets" / str(release["id"]) / asset["name"]
                    sys.stdout.buffer.write(path.read_bytes())
                    sys.exit(0)
        fail("gh: Not Found (HTTP 404)")
    elif endpoint.endswith("/assets?per_page=100"):
        assert rest == ["--paginate", "--slurp"], args
        wanted = int(endpoint[len(api) + 1:].split("/", 1)[0])
        paged(assets(next(r for r in releases() if r["id"] == wanted)))
    elif endpoint.startswith(f"{api}/") and endpoint[len(api) + 1:].isdigit() and not rest:
        if os.getenv("FAIL_RELEASE_GET"):
            fail("gh: Bad Gateway (HTTP 502)")
        wanted = int(endpoint[len(api) + 1:])
        print(json.dumps(next(r for r in releases() if r["id"] == wanted)))
    else:
        fail(f"unexpected fake gh arguments: {args!r}")
elif args[:2] == ["release", "create"]:
    tag = args[2]
    assert args[3:-1] == ["--repo", "example/arch", "--draft", "--target", "main", "--title",
                          f"Plasma Fusion full profile, set {tag.removeprefix('live-')}",
                          "--notes-file"], args
    counter = state / "next-id"
    number = int(counter.read_text()) if counter.exists() else 1000
    counter.write_text(str(number + 7))
    save(dict(id=number, tag_name=tag, name=args[9], draft=True, prerelease=False,
              body=Path(args[-1]).read_text(), target_commitish="main", created_at=clock()))
    if delay := os.getenv("HIDE_DRAFT_READS"):
        (state / "hidden").write_text(json.dumps([number, int(delay)]))
elif args[:2] == ["release", "upload"]:
    tag = args[2]
    assert args[3:5] == ["--repo", "example/arch"] and "--clobber" not in args, args
    release = by_tag(tag)
    assert release["draft"], "upload to a published release"
    folder = state / "assets" / str(release["id"])
    folder.mkdir(parents=True, exist_ok=True)
    files = [Path(f) for f in args[5:]]
    if any((folder / f.name).exists() for f in files):
        fail("asset under the same name already exists")
    for f in files:
        if f.name == os.getenv("FAIL_UPLOAD"):
            fail("simulated upload interruption")
        data = f.read_bytes()
        if f.name == os.getenv("CORRUPT_UPLOAD"):
            data = data[:-1] + bytes([data[-1] ^ 1])  # same size; only the bytes differ
        if f.name == os.getenv("INCOMPLETE_UPLOAD"):
            data = b""
            starters = state / "starters" / str(release["id"])
            starters.mkdir(parents=True, exist_ok=True)
            (starters / f.name).touch()
        (folder / f.name).write_bytes(data)
elif args[:2] == ["release", "edit"]:
    tag = args[2]
    assert args[3:] == ["--repo", "example/arch", "--draft=false", "--latest"], args
    release = by_tag(tag)
    if os.getenv("FAIL_EDIT") == "before":
        fail("simulated edit failure")
    release["draft"] = False
    save(release)
    (state / "edited").touch()
    if not os.getenv("EDIT_NOT_LATEST"):
        (state / "latest").write_text(str(release["id"]))
    if newer := os.getenv("EDIT_ADDS_NEWER"):
        # Another live release appears between publishing and pruning.
        save(dict(release, id=release["id"] + 1, tag_name=newer, created_at="2026-01-01T00:00:00Z"))
    if os.getenv("FAIL_EDIT") == "after":
        fail("simulated lost response")
elif args[:2] == ["release", "delete"]:
    tag = args[2]
    assert args[3:] == ["--repo", "example/arch", "--cleanup-tag", "--yes"], args
    release = by_tag(tag)
    assert not release["draft"] and not release["prerelease"], f"deleted {tag}"
    assert release["id"] != latest_id(), "deleted the latest release"
    if tag == os.getenv("FAIL_DELETE"):
        fail("simulated delete failure")
    (state / "releases" / f"{release['id']}.json").unlink()
    shutil.rmtree(state / "assets" / str(release["id"]), ignore_errors=True)
else:
    fail(f"unexpected fake gh arguments: {args!r}")
FAKE

cat >"$work/fake/curl" <<'FAKE'
#!/usr/bin/env python3
import os
import re
import sys
from pathlib import Path

args = sys.argv[1:]
for log in (os.environ["CURL_LOG"], os.environ["GH_LOG"]):
    with open(log, "a") as out:
        print("curl " + " ".join(args), file=out)
# The download is public: no token and no other credential.
secrets = [n for n in os.environ if re.search(r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY",
                                              n, re.IGNORECASE)]
if secrets:
    sys.exit(f"fake curl: credentials in the environment: {sorted(secrets)}")
if args != ["-q", "-fsSL", "--proto", "=https", "--max-time", "60", "--",
            "https://github.com/example/arch/releases/latest/download/set.json"]:
    sys.exit(f"unexpected fake curl arguments: {args!r}")
calls = len(Path(os.environ["CURL_LOG"]).read_text().splitlines())
state = Path(os.environ["GH_STATE"])
if os.getenv("CURL_FAIL"):
    print("curl: (22) The requested URL returned error: 404", file=sys.stderr)
    sys.exit(22)
if calls <= int(os.getenv("CURL_STALE", "0")):
    sys.stdout.buffer.write(Path(os.environ["CURL_STALE_FILE"]).read_bytes())
    sys.exit(0)
latest = state / "latest"
path = state / "assets" / latest.read_text() / "set.json" if latest.exists() else None
if path is None or not path.exists():
    sys.exit(22)
sys.stdout.buffer.write(path.read_bytes())
FAKE
chmod 700 "$work/fake/gh" "$work/fake/curl"

cat >"$work/seed.py" <<'PY'
"""seed.py TAG draft|published full|prerelease CREATED [--latest] [DIR...]: add a release."""
import json
import os
import shutil
import sys
from pathlib import Path

state = Path(os.environ["GH_STATE"])
tag, draft, prerelease, created, *rest = sys.argv[1:]
counter = state / "next-id"
number = int(counter.read_text()) if counter.exists() else 1000
counter.write_text(str(number + 7))
title = f"Plasma Fusion full profile, set {tag.removeprefix('live-')}"
release = dict(id=number, tag_name=tag, name=os.getenv("SEED_TITLE", title),
               draft=draft == "draft", prerelease=prerelease == "prerelease", body="",
               target_commitish=os.getenv("SEED_TARGET", "main"), created_at=created)
(state / "releases").mkdir(exist_ok=True)
(state / "releases" / f"{number}.json").write_text(json.dumps(release))
folder = state / "assets" / str(number)
folder.mkdir(parents=True)
for source in rest:
    if source == "--latest":
        (state / "latest").write_text(str(number))
        continue
    for path in sorted(Path(source).iterdir()):
        shutil.copyfile(path, folder / path.name)
print(number)
PY

cat >"$work/query.py" <<'PY'
"""query.py WHAT [TAG]: read the fake GitHub state."""
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["GH_STATE"])
what, *rest = sys.argv[1:]
releases = [json.loads(p.read_text()) for p in (state / "releases").glob("*.json")]
latest = state / "latest"
if what == "latest":
    print(next((r["tag_name"] for r in releases
                if latest.exists() and r["id"] == int(latest.read_text())), "none"))
elif what == "tags":
    print("\n".join(sorted(f"{r['tag_name']} {'draft' if r['draft'] else 'published'}"
                           for r in releases)))
else:
    found = [r for r in releases if r["tag_name"] == rest[0]]
    assert len(found) == 1, (rest[0], len(found))
    release = found[0]
    if what == "draft":
        print(str(release["draft"]).lower())
    elif what == "id":
        print(release["id"])
    elif what == "assets":
        folder = state / "assets" / str(release["id"])
        print("\n".join(sorted(p.name for p in folder.iterdir())))
    elif what == "body":
        print(release["body"], end="")
PY

cat >"$work/inject.py" <<'PY'
"""inject.py MODE ARG...: run publish-live's main() with one failure injected (R37)."""
import errno
import re
import subprocess
import sys
import tempfile

from arch_repo import live

mode, *argv = sys.argv[1:]
sys.argv = ["publish-live", *argv]
run, starts, edits = subprocess.run, [], []


def injected(*args, **kwargs):
    raise RuntimeError("injected")


def reread_cannot_start(command, *args, **kwargs):
    # gh cannot start when the publisher reads the release again after gh release edit failed.
    if command[:3] == ["gh", "release", "edit"]:
        edits.append(command)
    elif edits and command[:2] == ["gh", "api"] and re.fullmatch(
            r"repos/example/arch/releases/[0-9]+", command[2]):
        print(f"injected: {' '.join(command)} did not start", file=sys.stderr)
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", "gh")
    return run(command, *args, **kwargs)


def curl_cannot_start(command, *args, **kwargs):
    # curl cannot start: missing, not executable, fork failure or a subprocess error.
    if command[0] != "curl" or (mode == "curl-flaky" and len(starts) >= 2):
        return run(command, *args, **kwargs)
    starts.append(command)
    if mode in ("curl-missing", "curl-flaky"):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", "curl")
    if mode == "curl-not-executable":
        raise PermissionError(errno.EACCES, "Permission denied", "curl")
    if mode == "curl-fork":
        raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
    raise subprocess.SubprocessError("injected: curl did not start")


class FailingCleanup(tempfile.TemporaryDirectory):
    def __exit__(self, kind, *rest):
        super().__exit__(kind, *rest)
        if kind is None:
            raise OSError("injected cleanup failure")


if mode.startswith("curl-"):
    subprocess.run = curl_cannot_start
elif mode == "reread":
    subprocess.run = reread_cannot_start
elif mode == "verify":
    live.verify_latest = injected
elif mode == "resume":
    live.check_assets = injected
elif mode == "prune":
    live.prune = injected
elif mode == "cleanup":
    live.TemporaryDirectory = FailingCleanup
else:
    sys.exit(f"unknown mode {mode}")
status = live.main()
print(f"curl start attempts: {len(starts)}", file=sys.stderr)
sys.exit(status)
PY

query() { python "$work/query.py" "$@"; }
seed() { python "$work/seed.py" "$@"; }
set_latest() { printf '%s' "$(query id "$1")" >"$GH_STATE/latest"; }

GNUPGHOME=$(mktemp -d "$work/gpg.XXXXXX")
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf -- "$GNUPGHOME"' EXIT
# The pinned key is three days old, so a signature made two days ago can have expired.
then=$(($(date +%s) - 3 * 86400))
gpg --batch --faked-system-time "$then" --pinentry-mode loopback --passphrase '' \
  --quick-gen-key 'Repository <repo@example.test>' ed25519 sign never >"$work/gpg.log" 2>&1
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-gen-key 'Other <other@example.test>' ed25519 sign never >>"$work/gpg.log" 2>&1
fpr_of() {
  gpg --batch --with-colons --list-keys "$1" 2>>"$work/gpg.log" |
    awk -F: '$1 == "fpr" {print $10; exit}'
}
pin=$(fpr_of repo@example.test)
other=$(fpr_of other@example.test)
keys=$work/keys
mkdir "$keys"
printf '%s\n' "$pin" >"$keys/FINGERPRINT"
gpg --batch --armor --export "$pin" >"$keys/$key"

# A live set as sign-set.sh --db plasma-fusion-full writes it: packages, detached signatures,
# the signed database and file list, and set.json. KIND is rebuild (the default), promoted (a
# candidate with an approving status), candidate (no approval) or throwaway.
make_live() {
  local out=$1 n=$2 kind=${3-rebuild} input pkg ext
  input=$(mktemp -d "$work/input.XXXXXX")
  rmdir "$input"
  bash tests/make-fixture-set.sh "$input" "$n" \
    "$([ "$kind" = throwaway ] && echo throwaway || echo repo)"
  python - "$input/set.json" "$kind" <<'PY'
import json
import sys

path, kind = sys.argv[1:]
manifest = json.load(open(path))
if kind == "rebuild":
    manifest.update(kind="rebuild", target="extra", built_from="tag")
if kind == "promoted":
    manifest["approval"] = [dict(
        repo="archledger/kwin", commit=manifest["sources"]["kwin"]["commit"],
        context="full-profile/arch", state="success", description=f"set={manifest['set']}",
        target_url="https://example.test/lane", created_at="2026-12-12T06:00:00Z")]
with open(path, "w") as out:
    out.write(json.dumps(manifest, indent=2) + "\n")
PY
  mkdir "$out"
  cp "$input"/*.pkg.tar.zst "$input/set.json" "$out/"
  for pkg in "$out"/*.pkg.tar.zst; do
    gpg --batch --local-user "$pin!" --detach-sign "$pkg" 2>>"$work/gpg.log"
  done
  repo-add --sign --key "$pin" --include-sigs "$out/$db.db.tar.gz" "$out"/*.pkg.tar.zst \
    >>"$work/gpg.log" 2>&1
  for ext in db files; do
    rm "$out/$db.$ext" "$out/$db.$ext.sig"
    mv "$out/$db.$ext.tar.gz" "$out/$db.$ext"
    mv "$out/$db.$ext.tar.gz.sig" "$out/$db.$ext.sig"
  done
}

check_fakes() {
  if [[ $(command -v gh) != "$work/fake/gh" || ! -x $work/fake/gh ||
    $(command -v curl) != "$work/fake/curl" || ! -x $work/fake/curl ]]; then
    echo "the fake gh and curl are not the resolved executables" >&2
    exit 1
  fi
}

# run_publish EXPECTED WHY OUTDIR [OPTION...]
run_publish() {
  check_fakes
  local expected=$1 why=$2 out=$3 status=0
  shift 3
  : >"$GH_LOG"
  : >"$CURL_LOG"
  bash bin/publish-live.sh --repo example/arch --keys-dir "${KEYS_DIR:-$keys}" "$@" "$out" \
    >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$why" ] && ! grep -Fq -- "$why" "$work/output"; }; then
    cat "$work/output" >&2
    [ -z "$why" ] || why=" with \"$why\""
    echo "expected exit $expected$why; got exit $status" >&2
    exit 1
  fi
}

# run_injected EXPECTED WHY MODE OUTDIR [OPTION...]: publish OUTDIR with inject.py's failure MODE.
run_injected() {
  check_fakes
  local expected=$1 why=$2 mode=$3 out=$4 status=0
  shift 4
  : >"$GH_LOG"
  : >"$CURL_LOG"
  PYTHONPATH="$PWD" python -P "$work/inject.py" "$mode" --repo example/arch --keys-dir "$keys" \
    "$@" "$out" >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ] || ! grep -Fq -- "$why" "$work/output"; then
    cat "$work/output" >&2
    echo "$mode: expected exit $expected with \"$why\"; got exit $status" >&2
    exit 1
  fi
}

no_mutations() {
  if grep -Eq '^(release |curl )' "$GH_LOG"; then
    cat "$GH_LOG" >&2
    echo "expected no release change and no download" >&2
    exit 1
  fi
}

no_gh() {
  if [ -s "$GH_LOG" ] || [ -s "$CURL_LOG" ]; then
    cat "$GH_LOG" >&2
    echo "expected the refusal before any gh or curl call" >&2
    exit 1
  fi
}

save_state() { rm -rf "$work/saved-$1" && cp -a "$GH_STATE" "$work/saved-$1"; }
# The fake's "edited" marker means an edit in the current run (LIST_FAIL, LATEST_FAIL).
restore_state() {
  rm -rf "$GH_STATE" && cp -a "$work/saved-$1" "$GH_STATE" && rm -f "$GH_STATE/edited"
}
reset_state() { rm -rf "$GH_STATE" && mkdir "$GH_STATE"; }

# carried SET: the packages and signatures a newer live release carries from SET.
carried() { printf '%s\n' "$1"/*.pkg.tar.zst "$1"/*.pkg.tar.zst.sig; }

# same TEXT EXPECTED: the test image and archlinux:base have no diff or cmp.
same() {
  if [ "$1" != "$2" ]; then
    printf 'got:\n%s\nexpected:\n%s\n' "$1" "$2" >&2
    return 1
  fi
}

same_file() { same "$(sha256sum <"$1")" "$(sha256sum <"$2")"; }

# same_assets TAG SET [PREVIOUS]: the release holds exactly SET, the key and PREVIOUS's packages
# and signatures, byte for byte.
same_assets() {
  local tag=$1 folder path
  shift
  folder=$GH_STATE/assets/$(query id "$tag")
  same "$(query assets "$tag")" "$({
    printf '%s\n' "$1"/* "$keys/$key"
    if [ -n "${2-}" ]; then carried "$2"; fi
  } | sed 's|.*/||' | LC_ALL=C sort)"
  for path in "$1"/* "$keys/$key"; do same_file "$path" "$folder/${path##*/}"; done
  if [ -n "${2-}" ]; then
    while read -r path; do same_file "$path" "$folder/${path##*/}"; done < <(carried "$2")
  fi
}

s157=$work/s157
s158=$work/s158
s159=$work/s159
make_live "$s157" 157
make_live "$s158" 158
make_live "$s159" 159 promoted

check_verifies_what_it_publishes() {
  local bad=$work/bad pkg=kwin-fusion-6.8.4.pf1-158-x86_64.pkg.tar.zst fault now
  local -A why=(
    [other-key]="$pkg: not one good signature by $pin"
    [text-mode]="$pkg: not one good signature by $pin"
    [double]="$pkg: not one good signature by $pin"
    [expired]="$pkg: not one good signature by $pin"
    [bytes]="$pkg: sha256 differs from set.json"
    [db-other]="$db.db: not one good signature by $pin"
    [files-sig]="$db.files: not one good signature by $pin"
    [extra]="unexpected ['notes.txt']"
    [missing]="missing ['$db.files.sig']"
    [db-lacks-package]="$db.db does not list exactly the packages of set.json"
    [other-pin]="is not exactly the valid public key $other"
    [release-pin]="the owner's release key"
    [two-keys]="is not exactly the valid public key $pin"
    [revoked]="is not exactly the valid public key $pin"
  )
  now=$(date +%s)
  reset_state
  for fault in other-key text-mode double expired bytes db-other files-sig extra missing \
    db-lacks-package; do
    rm -rf "$bad"
    cp -a "$s158" "$bad"
    case $fault in
      other-key)
        gpg --batch --yes --local-user "$other!" -o "$bad/$pkg.sig" --detach-sign "$bad/$pkg" ;;
      text-mode)
        gpg --batch --yes --local-user "$pin!" --textmode -o "$bad/$pkg.sig" \
          --detach-sign "$bad/$pkg" ;;
      double) cat "$s158/$pkg.sig" "$s158/$pkg.sig" >"$bad/$pkg.sig" ;;
      expired)
        gpg --batch --yes --faked-system-time "$((now - 2 * 86400))" --local-user "$pin!" \
          --default-sig-expire 1d -o "$bad/$pkg.sig" --detach-sign "$bad/$pkg" ;;
      bytes) printf ' ' >>"$bad/$pkg" ;;
      db-other)
        gpg --batch --yes --local-user "$other!" -o "$bad/$db.db.sig" --detach-sign "$bad/$db.db" ;;
      files-sig) printf ' ' >>"$bad/$db.files" ;;
      extra) printf 'notes\n' >"$bad/notes.txt" ;;
      missing) rm "$bad/$db.files.sig" ;;
      db-lacks-package)
        mkdir "$work/partial"
        cp "$bad"/*.pkg.tar.zst "$work/partial/"
        rm "$work/partial/$pkg"
        repo-add --sign --key "$pin" --include-sigs "$work/partial/$db.db.tar.gz" \
          "$work/partial"/*.pkg.tar.zst >>"$work/gpg.log" 2>&1
        cp "$work/partial/$db.db.tar.gz" "$bad/$db.db"
        cp "$work/partial/$db.db.tar.gz.sig" "$bad/$db.db.sig"
        rm -rf "$work/partial" ;;
    esac 2>>"$work/gpg.log"
    run_publish 2 "${why[$fault]}" "$bad" --first
    no_gh
  done
  for kind in throwaway candidate; do
    rm -rf "$bad"
    make_live "$bad" 158 "$kind"
    run_publish 2 "$([ "$kind" = throwaway ] && echo throwaway || echo approval)" "$bad" --first
    no_gh
  done
  local wrong=$work/wrong-keys home
  for fault in other-pin release-pin two-keys revoked; do
    rm -rf "$wrong"
    cp -a "$keys" "$wrong"
    case $fault in
      other-pin) printf '%s\n' "$other" >"$wrong/FINGERPRINT" ;;
      release-pin) echo F35053398E3C80FE20891B82C10B8492BD7F30C6 >"$wrong/FINGERPRINT" ;;
      two-keys) gpg --batch --armor --export "$pin" "$other" >"$wrong/$key" ;;
      revoked)
        home=$(mktemp -d "$work/revoked.XXXXXX")
        gpg --homedir "$home" --batch --import "$keys/$key" 2>>"$work/gpg.log"
        sed 's/^:-----BEGIN/-----BEGIN/' "$GNUPGHOME/openpgp-revocs.d/$pin.rev" |
          gpg --homedir "$home" --batch --import 2>>"$work/gpg.log"
        gpg --homedir "$home" --batch --armor --export "$pin" >"$wrong/$key"
        gpgconf --homedir "$home" --kill all
        rm -rf "$home" ;;
    esac
    KEYS_DIR=$wrong run_publish 2 "${why[$fault]}" "$s158" --first
    no_gh
  done
  rm -rf "$bad" "$wrong"
  echo "  OK check_verifies_what_it_publishes: manifest, digests, database and strict signatures"
}

check_first_publication_needs_flag() {
  reset_state
  seed candidates published prerelease 2026-12-19T00:00:00Z >/dev/null
  # The caller names the live set its gate verified, or --first, never neither or both.
  run_publish 2 'one of the arguments --first --previous is required' "$s157"
  no_gh
  run_publish 2 'not allowed with argument' "$s157" --first --previous 156
  no_gh
  run_publish 2 'needs --first' "$s157" --previous 156
  no_mutations
  test "$(query latest)" = none
  run_publish 0 '' "$s157" --first
  test "$(query draft live-157)" = false
  test "$(query latest)" = live-157
  same_assets live-157 "$s157"
  test "$(query draft candidates)" = false
  query body live-157 >"$work/notes"
  for word in v6.8.4-pf1 abee39ca6aa15408b5ba1de1924c5cfd2e457e11 v0.9.1 \
    9ab68237adc08a2e845ab874a3b7aa580deada5c 'Qt 6.12.1' 'Plasma 6.8.4' 6.8.0 6.8.80; do
    grep -Fq -- "$word" "$work/notes"
  done
  save_state 157
  run_publish 2 'only for the first publication' "$s158" --first
  no_mutations
  echo "  OK check_first_publication_needs_flag: --first only without live; notes name the set"
}

check_waits_for_new_draft() {
  # Only the fifth post-create listing shows the draft. The initial read is for the baseline.
  restore_state 157
  HIDE_DRAFT_READS=4 run_publish 0 '' "$s158" --previous 157
  same "$(grep -c '^release create ' "$GH_LOG")" 1
  same "$(grep -c '^release upload ' "$GH_LOG")" 1
  same "$(grep -c '^release edit ' "$GH_LOG")" 1
  same "$(query latest)" live-158
  same_assets live-158 "$s158" "$s157"

  # One more missed listing must leave the draft untouched and the previous release latest.
  restore_state 157
  HIDE_DRAFT_READS=5 run_publish 2 'the new draft live-158 is not listed' "$s158" --previous 157
  same "$(grep -c '^api repos/example/arch/releases?per_page=100 ' "$GH_LOG")" 6
  same "$(grep -c '^release create ' "$GH_LOG")" 1
  same "$(grep -c '^release ' "$GH_LOG")" 1
  test ! -s "$CURL_LOG"
  same "$(query latest)" live-157
  same "$(query draft live-158)" true
  test ! -e "$GH_STATE/assets/$(query id live-158)"
  echo "  OK check_waits_for_new_draft: one create, bounded reads, no upload on timeout"
}

check_refuses_not_newer() {
  restore_state 157
  # Published, latest and identical, but its first publication needs --first to resume.
  run_publish 2 'rerun its first publication with --first' "$s157" --previous 156
  no_mutations
  # Another signing of set 157 is not what live-157 holds.
  make_live "$work/s157b" 157
  run_publish 2 'live-157 is published but differs from the signed set' "$work/s157b" --first
  no_mutations
  make_live "$work/s156" 156
  run_publish 2 'not newer than live set 157' "$work/s156" --previous 157
  no_mutations
  # The highest live number decides, not the release GitHub marks latest.
  seed live-160 published full 2026-12-01T00:00:00Z >/dev/null
  run_publish 2 'not newer than live set 160' "$s158" --previous 157
  no_mutations
  test "$(query latest)" = live-157
  echo "  OK check_refuses_not_newer: R must exceed every published live set"
}

check_carries_previous_generation() {
  restore_state 157
  run_publish 0 '' "$s158" --previous 157
  same_assets live-158 "$s158" "$s157"
  test "$(query latest)" = live-158
  cp "$GH_LOG" "$work/publish-158.log"
  save_state 158
  run_publish 0 '' "$s159" --previous 158
  same_assets live-159 "$s159" "$s158"
  if grep -q -- '-157-' <<<"$(query assets live-159)"; then
    echo "live-159 carries set 157" >&2
    exit 1
  fi
  local folder pkg=kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst fault swap=$work/swap
  local -A why=(
    [package-bytes]="live-157: $pkg: bytes differ from set 157's manifest"
    [package-sig]="live-157: $pkg: not one good signature by $pin"
    [db-sig]="live-157: $db.db: not one good signature by $pin"
    [manifest-swap]="live-157: the signed database does not list set.json's packages"
    [other-set]="live-157: set.json describes set 158"
    [missing]="live-157: $pkg.sig is missing or listed twice"
    [duplicate]="live-157: $pkg is missing or listed twice"
  )
  for fault in package-bytes package-sig db-sig manifest-swap other-set missing duplicate; do
    restore_state 157
    folder=$GH_STATE/assets/$(query id live-157)
    case $fault in
      package-bytes) printf ' ' >>"$folder/$pkg" ;;
      package-sig)
        gpg --batch --yes --local-user "$other!" -o "$folder/$pkg.sig" --detach-sign \
          "$folder/$pkg" ;;
      db-sig)
        gpg --batch --yes --local-user "$other!" -o "$folder/$db.db.sig" --detach-sign \
          "$folder/$db.db" ;;
      manifest-swap)
        # A validly signed package that set 157's signed database does not list.
        rm -rf "$swap"
        bash tests/make-fixture-set.sh "$swap" 157 repo wrong-source
        cp "$swap/$pkg" "$folder/$pkg"
        gpg --batch --yes --local-user "$pin!" -o "$folder/$pkg.sig" --detach-sign \
          "$folder/$pkg"
        python - "$folder/set.json" "$pkg" "$(sha256sum <"$folder/$pkg" | cut -d' ' -f1)" <<'PY'
import json
import sys

path, name, sha = sys.argv[1:]
manifest = json.load(open(path))
next(p for p in manifest["packages"] if p["file"] == name)["sha256"] = sha
with open(path, "w") as out:
    out.write(json.dumps(manifest, indent=2) + "\n")
PY
        ;;
      other-set) cp "$s158/set.json" "$folder/set.json" ;;
      missing) rm "$folder/$pkg.sig" ;;
      duplicate) export DUPLICATE_ASSET=$pkg ;;
    esac 2>>"$work/gpg.log"
    run_publish 2 "${why[$fault]}" "$s158" --previous 157
    unset DUPLICATE_ASSET
    no_mutations
    test "$(query latest)" = live-157
  done
  rm -rf "$swap"
  echo "  OK check_carries_previous_generation: P's verified packages and signatures, only P's"
}

# R40: the live set the caller's gate verified under arch-repo-publish must still be the newest
# live release below R, or nothing changes (exit 2).
check_refuses_a_live_set_the_gate_did_not_verify() {
  restore_state 157
  local moved='the caller verified live-156, but the newest live release below set 158 is live-157'
  run_publish 2 "$moved" "$s158" --previous 156
  no_mutations
  test "$(query latest)" = live-157
  # Live moved from 157 to 158 after the gate checked 157: set 159 is not published over it.
  restore_state 158
  moved='the caller verified live-157, but the newest live release below set 159 is live-158'
  run_publish 2 "$moved" "$s159" --previous 157
  no_mutations
  test "$(query latest)" = live-158
  local value
  for value in 0 -157 0157 157x ''; do
    run_publish 2 'positive set number' "$s159" --previous "$value"
    no_gh
  done
  run_publish 0 '' "$s159" --previous 158
  test "$(query latest)" = live-159
  echo "  OK check_refuses_a_live_set_the_gate_did_not_verify: live-N must still be the newest"
}

check_publishes_latest_only_after_full_upload() {
  python - "$work/publish-158.log" <<'PY'
import sys

rows = open(sys.argv[1]).read().splitlines()
create = [i for i, r in enumerate(rows) if r.startswith("release create live-158 ")]
uploads = [i for i, r in enumerate(rows) if r.startswith("release upload live-158 ")]
edits = [i for i, r in enumerate(rows) if r.startswith("release edit ")]
curls = [i for i, r in enumerate(rows) if r.startswith("curl ")]
reads = [i for i, r in enumerate(rows) if r.startswith("api repos/example/arch/releases/assets/")]
assert len(create) == 1 and uploads and len(edits) == 1, rows
assert rows[edits[0]] == "release edit live-158 --repo example/arch --draft=false --latest"
assert [r for r in rows if "--latest" in r] == [rows[edits[0]]], rows
assert create[0] < min(uploads) and max(uploads) < edits[0] < min(curls), rows
# GitHub's latest release is read back after the edit, before the download.
assert "api repos/example/arch/releases/latest" in rows[edits[0]:min(curls)], rows
# Every asset of the draft is read back by its ID after the last upload, before publishing:
# both sets' packages and signatures, the four database files, set.json and the key.
assert len([i for i in reads if max(uploads) < i < edits[0]]) == 9 * 4 + 6, rows
PY
  local pkg=plasma-fusion-full-0.9.1-158-any.pkg.tar.zst before
  restore_state 157
  FAIL_UPLOAD=$pkg run_publish 2 '' "$s158" --previous 157
  test "$(query draft live-158)" = true
  test "$(query latest)" = live-157
  if grep -Eq '^(release edit|curl)' "$GH_LOG"; then exit 1; fi
  before=$(query assets live-158)
  test -n "$before"
  run_publish 0 '' "$s158" --previous 157
  if grep -q '^release create' "$GH_LOG"; then exit 1; fi
  test "$(grep -c '^release upload live-158 ' "$GH_LOG")" = 1
  if grep '^release upload ' "$GH_LOG" | tr ' ' '\n' | sed -n 's|.*/||p' |
    grep -Fx -f <(printf '%s\n' "$before"); then
    echo "the resumed run uploaded an asset again" >&2
    exit 1
  fi
  same_assets live-158 "$s158" "$s157"
  test "$(query latest)" = live-158
  echo "  OK resume: an interrupted upload continues only with the missing assets"

  restore_state 157
  FAIL_EDIT=before run_publish 2 'still a draft' "$s158" --previous 157
  test "$(query draft live-158)" = true
  test "$(query latest)" = live-157
  run_publish 0 '' "$s158" --previous 157
  test "$(query latest)" = live-158
  restore_state 157
  FAIL_EDIT=after run_publish 0 '' "$s158" --previous 157
  test "$(query latest)" = live-158
  # The edit failed and the release cannot be read: only GitHub's latest can settle it.
  restore_state 157
  FAIL_EDIT=before FAIL_RELEASE_GET=1 run_publish 6 'state cannot be read' "$s158" --previous 157
  test "$(query draft live-158)" = true
  test "$(query latest)" = live-157
  test ! -s "$CURL_LOG"
  restore_state 157
  FAIL_EDIT=after FAIL_RELEASE_GET=1 run_publish 0 '' "$s158" --previous 157
  test "$(query latest)" = live-158
  echo "  OK check_publishes_latest_only_after_full_upload: draft, every asset, then --latest"
}

check_refuses_when_draft_assets_differ() {
  local pkg=plasma-fusion-style-0.9.1-158-x86_64.pkg.tar.zst variant
  for variant in digest no-digest; do
    restore_state 157
    if [ "$variant" = no-digest ]; then export NO_DRAFT_DIGEST=1; fi
    CORRUPT_UPLOAD=$pkg run_publish 5 "$pkg" "$s158" --previous 157
    test "$(query draft live-158)" = true
    test "$(query latest)" = live-157
    if grep -Eq '^(release edit|curl)' "$GH_LOG"; then exit 1; fi
    run_publish 5 "$pkg" "$s158" --previous 157
    if grep -Eq '^release (create|upload|edit)|^curl' "$GH_LOG"; then exit 1; fi
    test "$(query draft live-158)" = true
    unset NO_DRAFT_DIGEST
  done
  restore_state 157
  INCOMPLETE_UPLOAD=$pkg run_publish 5 "draft live-158: $pkg is an incomplete upload" "$s158" \
    --previous 157
  test "$(query draft live-158)" = true
  local extra=$work/extra
  mkdir -p "$extra"
  printf 'not part of the set\n' >"$extra/README"
  restore_state 157
  seed live-158 draft full 2026-12-20T00:00:00Z "$extra" >/dev/null
  run_publish 5 'unexpected' "$s158" --previous 157
  if grep -Eq '^(release |curl)' "$GH_LOG"; then exit 1; fi
  test "$(query draft live-158)" = true
  restore_state 157
  SEED_TITLE='Something else' seed live-158 draft full 2026-12-20T00:00:00Z >/dev/null
  run_publish 5 'title' "$s158" --previous 157
  no_mutations
  test "$(query draft live-158)" = true
  restore_state 157
  SEED_TARGET=feature seed live-158 draft full 2026-12-20T00:00:00Z >/dev/null
  run_publish 5 'target' "$s158" --previous 157
  no_mutations
  test "$(query draft live-158)" = true
  restore_state 157
  seed live-158 draft prerelease 2026-12-20T00:00:00Z >/dev/null
  run_publish 5 'prerelease' "$s158" --previous 157
  no_mutations
  test "$(query draft live-158)" = true
  restore_state 157
  seed live-158 draft full 2026-12-20T00:00:00Z >/dev/null
  seed live-158 draft full 2026-12-20T00:00:01Z >/dev/null
  run_publish 2 'more than one draft' "$s158" --previous 157
  no_mutations
  restore_state 157
  SEED_TITLE='Plasma Fusion full profile, set 158' seed live-0158 draft full \
    2026-12-20T00:00:00Z >/dev/null
  run_publish 2 'another tag' "$s158" --previous 157
  no_mutations
  rm -rf "$extra"
  echo "  OK check_refuses_when_draft_assets_differ: exit 5, still a draft, never latest"
}

check_refuses_inconsistent_baseline() {
  restore_state 158
  set_latest live-157
  run_publish 2 'latest release is not live-158' "$s159" --previous 158
  no_mutations
  # Only a confirmed absence (HTTP 404) of a latest release permits the first publication.
  local status
  for status in 500 403; do
    reset_state
    LATEST_STATUS=$status run_publish 2 'publish-live: gh api failed' "$s157" --first
    no_mutations
    test "$(query tags)" = ''
  done
  restore_state 157
  LIST_FAIL=always run_publish 2 'publish-live: gh api failed' "$s158" --previous 157
  no_mutations
  test "$(query latest)" = live-157
  # An unreadable listing is not an empty one.
  reset_state
  LIST_FAIL=always run_publish 2 'publish-live: gh api failed' "$s157" --first
  no_mutations
  test "$(query tags)" = ''
  restore_state 157
  seed live-150 published prerelease 2026-11-01T00:00:00Z >/dev/null
  run_publish 2 'prerelease' "$s158" --previous 157
  no_mutations
  reset_state
  seed nightly published full 2026-12-01T00:00:00Z --latest >/dev/null
  run_publish 2 'latest' "$s157" --first
  no_mutations
  echo "  OK check_refuses_inconsistent_baseline: latest, prerelease and foreign releases"
}

check_prunes_to_ten() {
  reset_state
  local n created s112=$work/s112 s113=$work/s113
  make_live "$s112" 112
  make_live "$s113" 113
  seed candidates published prerelease 2026-12-19T00:00:00Z >/dev/null
  # Created out of number order: live-103 is the newest by date and must still go.
  for n in 101 102 104 105 106 107 108 109 110 111; do
    created=$(printf '2026-11-%02dT00:00:00Z' "$((n - 100))")
    seed "live-$n" published full "$created" >/dev/null
  done
  seed live-103 published full 2026-12-18T00:00:00Z >/dev/null
  seed live-112 published full 2026-12-12T00:00:00Z --latest "$s112" >/dev/null
  seed live-0105 published full 2026-10-01T00:00:00Z >/dev/null
  seed nightly published prerelease 2026-10-02T00:00:00Z >/dev/null
  seed live-99 draft full 2026-10-03T00:00:00Z >/dev/null
  # gh resolves a tag to a draft or a published release, so live-102 is not safe to delete.
  seed live-102 draft full 2026-10-04T00:00:00Z >/dev/null
  save_state prune
  run_publish 0 'Keeping live-102' "$s113" --previous 112
  test "$(sed -n 's/^release delete \(live-[0-9]*\) .*/\1/p' "$GH_LOG" | LC_ALL=C sort)" = \
    $'live-101\nlive-103'
  test "$(grep -c '^Deleted live-10[13] and its tag$' "$work/output")" = 2
  grep '^release delete ' "$GH_LOG" | grep -Fvx -e \
    'release delete live-101 --repo example/arch --cleanup-tag --yes' -e \
    'release delete live-103 --repo example/arch --cleanup-tag --yes' && exit 1
  python - "$GH_LOG" <<'PY'
import sys

rows = open(sys.argv[1]).read().splitlines()
curls = [i for i, r in enumerate(rows) if r.startswith("curl ")]
deletes = [i for i, r in enumerate(rows) if r.startswith("release delete ")]
assert max(curls) < min(deletes), rows
PY
  same "$(query tags)" "$(printf '%s\n' candidates\ published live-0105\ published \
    live-102\ draft live-102\ published live-99\ draft \
    live-{104..113}\ published nightly\ published | LC_ALL=C sort)"
  test "$(query latest)" = live-113
  # Failures after a verified publication exit 13; the set stays published and latest, and a
  # rerun with the same output resumes the pruning.
  restore_state prune
  FAIL_DELETE=live-101 run_publish 13 'published and verified: live-113' "$s113" --previous 112
  grep -Fqx 'Deleted live-103 and its tag' "$work/output"
  test "$(query draft live-113)" = false
  test "$(query latest)" = live-113
  if grep -q 'live-103 ' <<<"$(query tags)"; then exit 1; fi
  grep -Fqx 'live-101 published' <<<"$(query tags)"
  run_publish 0 '' "$s113" --previous 112
  if grep -Eq '^release (create|upload|edit)' "$GH_LOG"; then exit 1; fi
  same "$(sed -n 's/^release delete \(live-[0-9]*\) .*/\1/p' "$GH_LOG")" live-101
  restore_state prune
  LIST_FAIL=after-edit run_publish 13 'published and verified: live-113' "$s113" --previous 112
  test "$(query latest)" = live-113
  if grep -q '^release delete' "$GH_LOG"; then exit 1; fi
  restore_state prune
  EDIT_ADDS_NEWER=live-114 run_publish 13 'published and verified: live-113' "$s113" --previous 112
  grep -Fq 'not the newest live release' "$work/output"
  test "$(query latest)" = live-113
  if grep -q '^release delete' "$GH_LOG"; then exit 1; fi
  # A rerun cannot resume past the newer release; the next publication prunes.
  run_publish 2 'set 113 is not newer than live set 114' "$s113" --previous 112
  no_mutations
  rm -rf "$s112" "$s113"
  echo "  OK check_prunes_to_ten: newest ten by set number; never candidates, drafts or others"
}

check_verifies_latest_after_publish() {
  restore_state 157
  CURL_STALE=99 CURL_STALE_FILE=$s157/set.json run_publish 6 'no automatic rollback' "$s158" \
    --previous 157
  test "$(wc -l <"$CURL_LOG")" = 5
  test "$(query draft live-158)" = false
  test "$(query latest)" = live-158
  if grep -q '^release delete' "$GH_LOG"; then exit 1; fi
  restore_state 157
  CURL_FAIL=1 run_publish 6 'set 158' "$s158" --previous 157
  test "$(wc -l <"$CURL_LOG")" = 5
  restore_state 157
  CURL_STALE=2 CURL_STALE_FILE=$s157/set.json run_publish 0 '' "$s158" --previous 157
  test "$(wc -l <"$CURL_LOG")" = 3
  # Published, but GitHub's latest release is still another one: no download, exit 6.
  restore_state 157
  EDIT_NOT_LATEST=1 run_publish 6 "live-158 is not GitHub's latest release" "$s158" --previous 157
  test "$(query draft live-158)" = false
  test "$(query latest)" = live-157
  test ! -s "$CURL_LOG"
  # Published, but GitHub's latest release cannot be read: say so, not that it is another one.
  restore_state 157
  LATEST_FAIL=after-edit run_publish 6 "GitHub's latest release could not be read" "$s158" \
    --previous 157
  if grep -Fq "is not GitHub's latest release" "$work/output"; then exit 1; fi
  test "$(query draft live-158)" = false
  test ! -s "$CURL_LOG"
  restore_state 157
  PUBLISH_LIVE_INTERVAL=ten run_publish 2 'PUBLISH_LIVE_INTERVAL' "$s158" --previous 157
  no_gh
  # Without the test override the tries are 10 seconds apart.
  : >"$CURL_LOG"
  env -u PUBLISH_LIVE_INTERVAL CURL_FAIL=1 PYTHONPATH="$PWD" python -P - <<'PY'
import time

from arch_repo import live

waits = []
time.sleep = waits.append
try:
    live.verify_latest("example/arch", 158, b"{}\n", live.retry_interval())
except live.LatestUnverified:
    pass
else:
    raise SystemExit("a failing download verified")
assert waits == [10] * 4, waits
PY
  test "$(wc -l <"$CURL_LOG")" = 5
  echo "  OK check_verifies_latest_after_publish: exit 6 after 5 tries 10 s apart, no rollback"
}

no_release_change() {
  if grep -Eq '^release ' "$GH_LOG"; then
    cat "$GH_LOG" >&2
    echo "expected no release change" >&2
    exit 1
  fi
}

# R35: a published live-R that is latest and byte for byte the signed output resumes with the
# latest check and pruning; anything else about a published live-R is refused.
check_resumes_after_publication() {
  reset_state
  CURL_FAIL=1 run_publish 6 'no automatic rollback' "$s157" --first
  run_publish 0 'live-157 is already published' "$s157" --first
  no_release_change
  test "$(grep -c '^curl ' "$GH_LOG")" = 1
  # Every asset of live-157 is read back by its ID before the resumed check.
  test "$(grep -c '^api repos/example/arch/releases/assets/' "$GH_LOG")" = 24

  restore_state 157
  CURL_FAIL=1 run_publish 6 'no automatic rollback' "$s158" --previous 157
  save_state published-158
  run_publish 0 'live-158 is already published' "$s158" --previous 157
  no_release_change
  # set 157's manifest, database, signature, packages and signatures, then all 42 of live-158
  test "$(grep -c '^api repos/example/arch/releases/assets/' "$GH_LOG")" = $((21 + 42))
  test "$(query latest)" = live-158
  # A rerun names the same verified live set; another is refused before live-158 counts as
  # published (exit 2, not 6).
  restore_state published-158
  run_publish 2 'the caller verified live-156' "$s158" --previous 156
  no_mutations

  restore_state published-158
  set_latest live-157
  run_publish 2 'live-158 is published but is not the latest release' "$s158" --previous 157
  no_mutations
  local folder pkg=plasma-fusion-style-0.9.1-158-x86_64.pkg.tar.zst
  restore_state published-158
  folder=$GH_STATE/assets/$(query id live-158)
  python - "$folder/$pkg" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = path.read_bytes()
path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
PY
  run_publish 2 'live-158 is published but differs from the signed set' "$s158" --previous 157
  no_mutations
  restore_state published-158
  printf 'not part of the set\n' >"$GH_STATE/assets/$(query id live-158)/README"
  run_publish 2 'live-158 is published but differs from the signed set' "$s158" --previous 157
  no_mutations
  restore_state published-158
  seed live-158 draft full 2026-12-20T00:00:00Z >/dev/null
  run_publish 2 'a draft also claims live-158' "$s158" --previous 157
  no_mutations
  restore_state published-158
  run_publish 2 'only for the first publication' "$s158" --first
  no_mutations
  echo "  OK check_resumes_after_publication: only an identical, latest live-R resumes"
}

# R36: gh and curl never see the signing key; only gh sees the GitHub token.
check_keeps_secrets_from_children() {
  restore_state 157
  ARCH_REPO_SIGNING_KEY=not-a-key OTHER_SECRET=x GH_ENTERPRISE_TOKEN=y GH_TOKEN=test-gh \
    GITHUB_TOKEN=test-github FAKE_GH_AUTH=1 run_publish 0 '' "$s158" --previous 157
  grep -q '^release edit ' "$GH_LOG"
  test "$(grep -c '^curl ' "$GH_LOG")" = 1
  test "$(query latest)" = live-158
  echo "  OK check_keeps_secrets_from_children: no signing key or other credential in gh or curl"
}

# R37: once live-R may be published, an unexpected failure exits 6 until the latest check has
# passed and 13 after it; exit 2 stays "no published release changed".
check_maps_failures_by_stage() {
  local mode unverified='publish-live: live-158 may be published but is not verified'
  local verified='publish-live: published and verified: live-158'
  for mode in curl-missing curl-not-executable curl-fork curl-subprocess; do
    restore_state 157
    run_injected 6 'did not serve set 158 in 5 tries' "$mode" "$s158" --previous 157
    grep -Fqx 'curl start attempts: 5' "$work/output"
    test ! -s "$CURL_LOG"
    test "$(query draft live-158)" = false
    test "$(query latest)" = live-158
    if grep -q '^release delete' "$GH_LOG"; then exit 1; fi
  done
  # A try that cannot start counts as one failed try; the next may pass.
  restore_state 157
  run_injected 0 'Published live-158' curl-flaky "$s158" --previous 157
  grep -Fqx 'curl start attempts: 2' "$work/output"
  test "$(wc -l <"$CURL_LOG")" = 1
  # gh release edit failed and the release cannot be read again because gh does not start: the
  # edit may have published live-158 (FAIL_EDIT=after did, before did not), so exit 6, never 2.
  local edit
  for edit in before after; do
    restore_state 157
    FAIL_EDIT=$edit run_injected 6 "$unverified: [Errno 2] No such file or directory: 'gh'" \
      reread "$s158" --previous 157
    grep -Eq '^injected: gh api repos/example/arch/releases/[0-9]+ did not start$' "$work/output"
    test ! -s "$CURL_LOG"
    if grep -q '^release delete' "$GH_LOG"; then exit 1; fi
    if [ "$edit" = before ]; then
      test "$(query draft live-158)" = true
      test "$(query latest)" = live-157
    else
      test "$(query draft live-158)" = false
      test "$(query latest)" = live-158
    fi
  done
  restore_state 157
  run_injected 6 "$unverified: RuntimeError: injected" verify "$s158" --previous 157
  test "$(query draft live-158)" = false
  # On the resume path live-R is already published.
  restore_state published-158
  run_injected 6 "$unverified: RuntimeError: injected" resume "$s158" --previous 157
  if grep -Eq '^(release |curl )' "$GH_LOG"; then exit 1; fi
  restore_state 157
  run_injected 13 "$verified; RuntimeError: injected" prune "$s158" --previous 157
  test "$(query latest)" = live-158
  restore_state 157
  run_injected 13 "$verified; injected cleanup failure" cleanup "$s158" --previous 157
  test "$(query latest)" = live-158
  # The same unexpected failure while live-158 is still a draft is exit 2.
  restore_state 157
  run_injected 2 'publish-live: RuntimeError: injected' resume "$s158" --previous 157
  test "$(query draft live-158)" = true
  test "$(query latest)" = live-157
  if grep -Eq '^(release (upload|edit|delete)|curl )' "$GH_LOG"; then exit 1; fi
  echo "  OK check_maps_failures_by_stage: 6 until the latest check passes, 13 after, 2 before"
}

check_documents_exit_codes() {
  local code
  bash bin/publish-live.sh --help >"$work/help"
  for code in 0 2 5 6 13; do
    grep -Eq "^  $code +[a-z]" "$work/help"
  done
  grep -Fq -- '--previous N' "$work/help"
  echo "  OK check_documents_exit_codes: --help lists 0, 2, 5, 6 and 13, and --previous"
}

check_verifies_what_it_publishes
check_first_publication_needs_flag
check_waits_for_new_draft
check_refuses_not_newer
check_carries_previous_generation
check_refuses_a_live_set_the_gate_did_not_verify
check_publishes_latest_only_after_full_upload
check_refuses_when_draft_assets_differ
check_refuses_inconsistent_baseline
check_prunes_to_ten
check_verifies_latest_after_publish
check_resumes_after_publication
check_keeps_secrets_from_children
check_maps_failures_by_stage
check_documents_exit_codes
