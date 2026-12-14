#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/promote.sh against a fake GitHub and tiny Arch mirrors, offline (R29).
#
# - GitHub: the worlds of tests/promote_world.py (releases and their assets, Actions artifacts and
#   run attempts, files at commits, commit statuses, the owner's tags), served by a fake gh and, in
#   a copy of the tree, a fake bin/verify-tag.py.
# - Arch: mirrors that the real pacman reads from file:// URLs, as root, since bin/resolve.sh and
#   bin/arch-versions.sh run pacman -Sy. Shims in the tree's copy can drop or mangle a probe's row
#   or fail a resolution, and record each verify-provenance.sh and sign-set.sh run.
# - The key: a disposable one in a temporary GNUPGHOME, passed in PRIVATE_FIXTURE, a name the
#   credential filters do not match, so only bin/promote.sh's own export -n keeps it from the
#   checks. Sentinels first on PATH (gh, bash, python, python3, gpg, git, curl, pacman,
#   pacman-conf, repo-add, bsdtar, vercmp, and the mktemp, chmod, ln and rm promote.sh runs around
#   signing) record any process that saw it, and gpg each key import.
#   sign-set.sh must get no token variable. A refusal must leave no key import, no sign-set.sh
#   run, no output and no publish-args file; a write that fails after signing, no publish-args file.
#
#   bash tests/promote-unit.sh DIR [CHECK...]
set -euo pipefail

work=$1
shift
if [ "$EUID" != 0 ]; then
  echo "promote's probes run pacman -Sy, which needs root: run in a container" >&2
  exit 1
fi
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN ARCH_REPO_SIGNING_KEY
L=$work
mkdir "$L/fake" "$L/keys" "$L/worlds" "$L/mirrors" "$L/sets" "$L/afiles" "$L/tree"
export WORLD_POOL=$L/pool
export IMPORTS=$L/imports LEAKS=$L/leaks GH_LOG=$L/gh.log TAG_LOG=$L/tags.log
export SIGN_LOG=$L/sign.log PROV_LOG=$L/provenance.log
export ATTEST_TEMPLATE=$PWD/tests/fixtures/attestation-current-run.json
repo=archledger/plasma-fusion-full-arch
KW=archledger/kwin
PF=archledger/plasma-fusion
ARCH=full-profile/arch
FED=full-profile/fedora
HEAD=37aa7efac481a56c98d1fd75046a69b910cd910a
read -r K1 P1 _ < <(python -c 'import json
s = json.load(open("tests/fixtures/set-157.json"))["sources"]
print(s["kwin"]["commit"], s["plasma_fusion"]["commit"], s["recipes"]["commit"])')
K2=$(printf '1%.0s' {1..40})
P2=$(printf '2%.0s' {1..40})
R2=$(printf '3%.0s' {1..40})
P3=$(printf '4%.0s' {1..40})

W() { python tests/promote_world.py "$@"; }
wd() { echo "$L/worlds/$1"; }
# world NAME [FROM]: a new world, empty or a copy of FROM.
world() {
  if [ $# = 2 ]; then cp -a "$(wd "$2")" "$(wd "$1")"; else W init "$(wd "$1")"; fi
}
S=$L/sets
A=$L/afiles

# The repository key, disposable: FINGERPRINT pins it, never-sign.fpr holds the release key.
GNUPGHOME=$(mktemp -d "$L/gnupg.XXXXXX")
export GNUPGHOME
trap 'gpgconf --kill all >/dev/null 2>&1 || :' EXIT
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Promote Fixture <promote@example.test>' ed25519 sign 1d >/dev/null 2>&1
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Other Fixture <other@example.test>' ed25519 sign 1d >/dev/null 2>&1
fpr=$(gpg --batch --with-colons --list-secret-keys promote@example.test 2>/dev/null |
  awk -F: '$1 == "fpr" {print $10; exit}')
other=$(gpg --batch --with-colons --list-secret-keys other@example.test 2>/dev/null |
  awk -F: '$1 == "fpr" {print $10; exit}')
keys=$L/keys
printf '%s\n' "$fpr" >"$keys/FINGERPRINT"
gpg --batch --armor --export "$fpr" >"$keys/plasma-fusion-full-arch.asc"
cp keys/never-sign.fpr "$keys/"
private=$(gpg --batch --armor --export-secret-keys "$fpr")

# The tree's copy: a fake bin/verify-tag.py and shims around four scripts.
tree=$L/tree
cp -a bin lib arch_repo keys image.ref recipes.ref "$tree/"
for name in sign-set verify-provenance resolve arch-versions; do
  mv "$tree/bin/$name.sh" "$tree/bin/$name.real.sh"
done
cat >"$tree/bin/sign-set.sh" <<'SH'
#!/bin/bash
# promote-unit.sh: records each signing run, every token variable it got (any name with TOKEN in
# it, as the credential filters match) and which key variables it got, then the real sign-set.sh
# signs. Once it has signed, WRITE_LIMIT caps the size of the files promote.sh can write (as a
# full disk would), or ARGS_APPEAR appears as the publish-args file, as if written meanwhile.
tokens=''
for name in $(compgen -e); do
  if [[ ${name^^} == *TOKEN* ]]; then tokens+=" $name"; fi
done
printf '%s | tokens:%s | env:%s%s\n' "$*" "$tokens" "${PRIVATE_FIXTURE:+ PRIVATE_FIXTURE}" \
  "${ARCH_REPO_SIGNING_KEY:+ ARCH_REPO_SIGNING_KEY}" >>"$SIGN_LOG"
if [ -z "${WRITE_LIMIT-}${ARGS_APPEAR-}" ]; then exec bash "${0%/*}/sign-set.real.sh" "$@"; fi
bash "${0%/*}/sign-set.real.sh" "$@" || exit
if [ -n "${ARGS_APPEAR-}" ]; then printf '%s\n' "$ARGS_APPEAR" >"${SIGN_LOG%/*}/publish-args"; fi
if [ -n "${WRITE_LIMIT-}" ]; then
  (
    unset PRIVATE_FIXTURE ARCH_REPO_SIGNING_KEY
    exec prlimit --pid "$PPID" --fsize="$WRITE_LIMIT"
  )
fi
SH
cat >"$tree/bin/verify-provenance.sh" <<'SH'
#!/bin/bash
# promote-unit.sh: records each provenance check, then the real one runs.
printf '%s\n' "$*" >>"$PROV_LOG"
exec bash "${0%/*}/verify-provenance.real.sh" "$@"
SH
cat >"$tree/bin/resolve.sh" <<'SH'
#!/bin/bash
# promote-unit.sh: FAIL_RESOLVE, a text in the arguments, makes that resolution fail (exit 3).
if [ -n "${FAIL_RESOLVE-}" ] && [[ "$*" == *"$FAIL_RESOLVE"* ]]; then
  echo "resolve.sh: a forced failure" >&2
  exit 3
fi
exec bash "${0%/*}/resolve.real.sh" "$@"
SH
cat >"$tree/bin/arch-versions.sh" <<'SH'
#!/bin/bash
# promote-unit.sh: the real probe's answer without DROP_ROW's row, MANGLE_ROW's row malformed,
# after PROBE_DELAY seconds.
set -euo pipefail
if [ -n "${PROBE_DELAY-}" ]; then sleep "$PROBE_DELAY"; fi
answer=$(bash "${0%/*}/arch-versions.real.sh" "$@")
while IFS= read -r line; do
  name=${line%% *}
  if [ "$name" = "${DROP_ROW-}" ]; then continue; fi
  if [ "$name" = "${MANGLE_ROW-}" ]; then line="$name ?"; fi
  printf '%s\n' "$line"
done <<<"$answer"
SH
cat >"$tree/bin/verify-tag.py" <<'PY'
#!/usr/bin/env python3
"""A fake verify-tag.py: the owner's tags are $GH_STATE/tags.json, repo to tag to commit."""
import json
import os
import re
import sys
from pathlib import Path

with open(os.environ["TAG_LOG"], "a") as log:
    print(*sys.argv[1:], file=log)
leaked = [n for n in os.environ if n in ("PRIVATE_FIXTURE", "ARCH_REPO_SIGNING_KEY") or re.search(
    r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY", n, re.IGNORECASE)]
if leaked:
    with open(os.environ["LEAKS"], "a") as out:
        print(f"verify-tag.py saw {leaked}", file=out)
    sys.exit(8)
url, tag, commit = sys.argv[1:]
repo = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)\.git", url)[1]
tags = json.loads((Path(os.environ["GH_STATE"]) / "tags.json").read_text()).get(repo, {})
if tag not in tags:
    sys.exit(print(f"verify-tag: tag {tag} not found at {url}", file=sys.stderr) or 8)
if tags[tag] != commit:
    sys.exit(print(f"verify-tag: tag {tag} points at {tags[tag]}, not {commit}",
                   file=sys.stderr) or 8)
print(f"verify-tag: tag {tag} is on {commit}")
PY
chmod 755 "$tree/bin/"*.sh "$tree/bin/verify-tag.py"

# Sentinels: each records a process that saw the key's variable, then runs the real program. bash
# may see it only as promote.sh itself or sign-set.sh (the shim or the real one). gpg also records
# each key import or generation; curl only records that it ran, and fails: promote.sh downloads
# nothing with it.
cat >"$L/sentinel" <<'SH'
#!/bin/bash
name=$1 real=$2
shift 2
case $name:${1-} in
  bash:*/promote.sh | bash:*/sign-set.sh | bash:*/sign-set.real.sh) ;;
  *)
    for v in PRIVATE_FIXTURE ARCH_REPO_SIGNING_KEY; do
      if [ -n "${!v+x}" ]; then printf '%s saw %s: %s\n' "$name" "$v" "$*" >>"${LEAKS:?}"; fi
    done
    ;;
esac
if [ "$name" = gpg ]; then
  for arg; do
    case $arg in
      --import | --quick-generate-key | --gen-key)
        printf 'gpg %s\n' "$*" >>"${IMPORTS:?}"
        break
        ;;
    esac
  done
fi
if [ "$name" = curl ]; then
  printf 'curl %s\n' "$*" >>"${LEAKS:?}"
  exit 7
fi
exec "$real" "$@"
SH
chmod 755 "$L/sentinel"
for tool in bash python python3 gpg git curl pacman pacman-conf repo-add bsdtar vercmp mktemp \
  chmod ln rm; do
  printf '#!/bin/bash\nexec %q %q %q "$@"\n' "$L/sentinel" "$tool" "$(command -v "$tool")" \
    >"$L/fake/$tool"
  chmod 755 "$L/fake/$tool"
done
cat >"$L/fake/gh" <<'PY'
#!/usr/bin/env python3
"""A fake gh: the world in $GH_STATE (tests/promote_world.py). With GH_STATE_LATER, every call
from the second release listing on reads that world instead, as when live changes meanwhile."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
leaked = [n for n in os.environ if n in ("PRIVATE_FIXTURE", "ARCH_REPO_SIGNING_KEY") or (
    n not in ("GH_TOKEN", "GITHUB_TOKEN") and re.search(
        r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY", n, re.IGNORECASE))]
if leaked:
    with open(os.environ["LEAKS"], "a") as out:
        print(f"gh saw {leaked}", file=out)
    sys.exit("fake gh: credentials in the environment")
state = Path(os.environ["GH_STATE"])
if os.environ.get("GH_STATE_LATER") and Path(
        os.environ["GH_LOG"]).read_text().count("/releases?per_page=100 ") > 1:
    state = Path(os.environ["GH_STATE_LATER"])
repo = "archledger/plasma-fusion-full-arch"
api = f"repos/{repo}"


def fail(status):
    print(f"gh: fake error (HTTP {status})", file=sys.stderr)
    sys.exit(1)


def unexpected():
    print(f"unexpected fake gh arguments: {args!r}", file=sys.stderr)
    sys.exit(2)


def show(obj):
    print(json.dumps(obj))


if args[:2] == ["attestation", "verify"]:
    path, options = Path(args[2]), args[3:]
    expect = ["--repo", repo, "--signer-workflow", f"{repo}/.github/workflows/build.yml",
              "--source-ref", "refs/heads/main", "--source-digest", "COMMIT",
              "--deny-self-hosted-runners", "--format", "json"]
    if len(options) != len(expect) or any(a != b for a, b in zip(options, expect)
                                          if b != "COMMIT"):
        unexpected()
    conf = json.loads((state / "attest.json").read_text())
    data = json.loads(Path(os.environ["ATTEST_TEMPLATE"]).read_text())
    result = data[0]["verificationResult"]
    cert = result["signature"]["certificate"]
    cert["runInvocationURI"] = (f"https://github.com/{repo}/actions/runs/{conf['run']}"
                                f"/attempts/{conf['attempt']}")
    cert["sourceRepositoryDigest"] = conf["commit"]
    subject = result["statement"]["subject"][0]
    subject["name"] = path.name
    # Only what the build attested: its own digest of each package, whatever the file holds now.
    if path.name not in conf["digests"]:
        print("gh: no attestations found", file=sys.stderr)
        sys.exit(1)
    subject["digest"]["sha256"] = conf["digests"][path.name]
    show(data)
    sys.exit(0)
if args[:1] != ["api"]:
    unexpected()
headers, flags, endpoint, rest = [], [], None, args[1:]
while rest:
    if rest[0] == "-H" and len(rest) > 1:
        headers.append(rest[1])
        rest = rest[2:]
    elif rest[0] in ("--paginate", "--slurp"):
        flags.append(rest.pop(0))
    elif endpoint is None and not rest[0].startswith("-"):
        endpoint = rest.pop(0)
    else:
        unexpected()
paged = flags == ["--paginate", "--slurp"]
if (flags and not paged) or endpoint is None:
    unexpected()
forced = state / "fail"
for line in forced.read_text().splitlines() if forced.exists() else []:
    pattern, status = line.rsplit(" ", 1)
    if re.fullmatch(pattern, endpoint):
        fail(int(status))
releases = json.loads((state / "releases.json").read_text())


def assets(release_id):
    folder = state / "assets" / str(release_id)
    out = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        data = path.read_bytes()
        number = int(hashlib.sha256(f"{release_id}/{path.name}".encode()).hexdigest()[:10], 16)
        out.append(dict(id=number + 1, name=path.name.split("#")[0], size=len(data),
                        state="uploaded", digest="sha256:" + hashlib.sha256(data).hexdigest(),
                        file=str(path)))
    return out


def match(pattern):
    return re.fullmatch(pattern, endpoint)


if endpoint == f"{api}/releases?per_page=100" and paged and not headers:
    show([releases])
elif endpoint == f"{api}/releases/latest" and not flags and not headers:
    latest = state / "latest"
    if not latest.exists():
        fail(404)
    show(next(r for r in releases if r["id"] == int(latest.read_text())))
elif endpoint == f"{api}/releases/tags/candidates" and not flags and not headers:
    found = [r for r in releases if r["tag_name"] == "candidates"]
    show(found[0]) if found else fail(404)
elif (m := match(re.escape(api) + r"/releases/([0-9]+)/assets\?per_page=100")) and paged:
    show([[{k: v for k, v in a.items() if k != "file"} for a in assets(int(m[1]))]])
elif ((m := match(re.escape(api) + r"/releases/assets/([0-9]+)"))
      and headers == ["Accept: application/octet-stream"] and not flags):
    for release in releases:
        for asset in assets(release["id"]):
            if asset["id"] == int(m[1]):
                sys.stdout.buffer.write(Path(asset["file"]).read_bytes())
                sys.exit(0)
    fail(404)
elif (m := match(re.escape(api) + r"/actions/artifacts/([0-9]+)")) and not flags and not headers:
    meta = state / "artifacts" / m[1] / "meta.json"
    show(json.loads(meta.read_text())) if meta.exists() else fail(404)
elif (m := match(re.escape(api) + r"/actions/artifacts/([0-9]+)/zip")) and not flags:
    archive = state / "artifacts" / m[1] / "archive.zip"
    if not archive.exists():
        fail(410)
    sys.stdout.buffer.write(archive.read_bytes())
elif (m := match(re.escape(api) + r"/actions/runs/([0-9]+)/attempts/([0-9]+)")) and not flags:
    run = state / "runs" / m[1] / f"{m[2]}.json"
    show(json.loads(run.read_text())) if run.exists() else fail(404)
elif ((m := match(r"repos/([^/]+/[^/]+)/contents/(.+)\?ref=([0-9a-f]{40})"))
      and headers == ["Accept: application/vnd.github.raw+json"] and not flags):
    path = state / "contents" / m[1] / m[3] / m[2]
    if not path.exists():
        fail(404)
    sys.stdout.buffer.write(path.read_bytes())
elif (m := match(r"repos/([^/]+/[^/]+)/commits/([0-9a-f]{40})/statuses\?per_page=100")) and paged:
    path = state / "statuses" / m[1] / f"{m[2]}.json"
    show([json.loads(path.read_text()) if path.exists() else []])
else:
    unexpected()
PY
chmod 755 "$L/fake/gh"
fakes_resolved() {
  local name
  for name in gh bash python python3 gpg git curl pacman pacman-conf repo-add bsdtar vercmp \
    mktemp chmod ln rm; do
    if [ "$(PATH="$L/fake:$PATH" command -v "$name")" != "$L/fake/$name" ]; then
      echo "the fake $name is not the resolved executable" >&2
      exit 1
    fi
  done
}

CHECK=setup
PUBLISH_ARGS=''
AFTER_SIGNING=''
# verdict EXPECTED REASON STATUS: the run ended as expected and no checking process saw the key.
# A refusal imported no key, ran no sign-set.sh and wrote no output; a promotion imported the key
# once, in its one sign-set.sh run, which got no token, and wrote exactly what publish-live.sh
# publishes. With AFTER_SIGNING (the publish-args file's content afterwards, or "none" for no
# file), the run signed like a promotion and then failed to write the publish arguments.
verdict() {
  local expected=$1 reason=$2 status=$3
  if [ "$status" != "$expected" ] || { [ -n "$reason" ] && ! grep -Fq -- "$reason" "$L/log"; }; then
    cat "$L/log" >&2
    tail -3 "$GH_LOG" | sed 's/^/  last gh call: /' >&2
    echo "$CHECK: expected exit $expected and '$reason'; got exit $status" >&2
    exit 1
  fi
  if [ -s "$LEAKS" ]; then
    cat "$LEAKS" >&2
    echo "$CHECK: a process other than sign-set.sh saw the key's variable, or curl ran" >&2
    exit 1
  fi
  if compgen -G "$L/.promote.*" >/dev/null || compgen -G "$L/.sign-set.*" >/dev/null ||
    compgen -G "$L/.publish-args.*" >/dev/null; then
    echo "$CHECK: a staging directory or temporary file was left behind" >&2
    exit 1
  fi
  if [ "$expected" != 0 ] && [ -z "$AFTER_SIGNING" ]; then
    if [ -s "$IMPORTS" ] || [ -s "$SIGN_LOG" ] || [ -e "$L/out" ] ||
      [ -e "$L/publish-args" ]; then
      cat "$IMPORTS" "$SIGN_LOG" >&2
      echo "$CHECK: refused, but a key was imported, sign-set.sh ran, or $L/out or" \
        "$L/publish-args exists" >&2
      exit 1
    fi
  else
    # R46: exactly one line, --first or --previous P, as sign-set.sh signed: with --first or
    # against a live baseline. Nothing unless asked for. After a failed write, no file of
    # promote.sh's, not even an empty or truncated one; one that appeared meanwhile stays.
    if [ -n "$AFTER_SIGNING" ]; then
      if [ "$(cat -- "$L/publish-args" 2>/dev/null || echo none)" != "$AFTER_SIGNING" ]; then
        echo "$CHECK: the publish-args file is not '$AFTER_SIGNING' after a failed write" >&2
        exit 1
      fi
    elif [ -n "$PUBLISH_ARGS" ]; then
      local line
      if [ ! -f "$PUBLISH_ARGS" ] || [ -L "$PUBLISH_ARGS" ]; then
        echo "$CHECK: promoted, but no publish arguments were written" >&2
        exit 1
      fi
      line=$(cat "$PUBLISH_ARGS")
      local first=no previous=no
      if [ "$line" = --first ] && grep -q -- ' --first ' "$SIGN_LOG"; then first=yes; fi
      if [[ $line =~ ^--previous\ [1-9][0-9]*$ ]] && grep -q -- '--live-baseline' "$SIGN_LOG"; then
        previous=yes
      fi
      if [ "$(wc -l <"$PUBLISH_ARGS")" != 1 ] || [ "$first$previous" = nono ]; then
        cat "$PUBLISH_ARGS" "$SIGN_LOG" >&2
        echo "$CHECK: the publish arguments are not one line that matches the signing" >&2
        exit 1
      fi
      # The mode a new file gets: 0666 less the umask.
      if [ "$(stat -c %a -- "$PUBLISH_ARGS")" != "$(printf '%o' $((0666 & ~$(umask))))" ]; then
        echo "$CHECK: the publish-args file has mode $(stat -c %a -- "$PUBLISH_ARGS")" >&2
        exit 1
      fi
    elif [ -e "$L/publish-args" ]; then
      echo "$CHECK: publish arguments written though not asked for" >&2
      exit 1
    fi
    if [ "$(grep -c -- '--import' "$IMPORTS")" != 1 ] || [ "$(wc -l <"$SIGN_LOG")" != 1 ]; then
      cat "$IMPORTS" "$SIGN_LOG" >&2
      echo "$CHECK: expected one key import in one sign-set.sh run" >&2
      exit 1
    fi
    # The token stays with the checks: sign-set.sh, like build.yml's signing step, gets none.
    if ! grep -q ' | tokens: | env:' "$SIGN_LOG"; then
      cat "$SIGN_LOG" >&2
      echo "$CHECK: sign-set.sh got a token" >&2
      exit 1
    fi
    PYTHONPATH=$tree python - "$keys" "$L/out" <<'PY' ||
import sys
import tempfile
from pathlib import Path

from arch_repo.live import Verifier, verify_output

with tempfile.TemporaryDirectory() as home:
    verify_output(Path(sys.argv[2]), Verifier(Path(sys.argv[1]), Path(home)))
PY
      { echo "$CHECK: the output is not what publish-live.sh publishes" >&2; exit 1; }
  fi
}

# promote EXPECTED REASON WORLD AFILE [set=N] [mirror=NAME] [publish-args=no] [key-env=default]
#   [after-signing=CONTENT] [ENV=VALUE...] [-- OPTION...]: run bin/promote.sh for set N (160) of
# WORLD with the proposed evidence AFILE, [extra] at the mirror NAME (base), as Task 11's promote
# job would, and judge it (verdict). It asks for --publish-args $L/publish-args unless
# publish-args=no, and passes the key in PRIVATE_FIXTURE with --key-env, or with key-env=default in
# ARCH_REPO_SIGNING_KEY without it. after-signing=CONTENT sets AFTER_SIGNING (verdict); promote.sh
# then runs with SIGXFSZ ignored, so a WRITE_LIMIT fails its writes as a full disk would instead
# of killing it, and writes its messages to a pipe, which the limit does not cover.
promote() {
  local expected=$1 reason=$2 world=$3 afile=$4 n=160 mirror=base status=0 envs=() opts=()
  local key=(PRIVATE_FIXTURE="$private") key_opts=(--key-env PRIVATE_FIXTURE)
  local publish=(--publish-args "$L/publish-args") run
  PUBLISH_ARGS=$L/publish-args
  AFTER_SIGNING=''
  shift 4
  while [ $# -gt 0 ]; do
    case $1 in
      --) shift; opts=("$@"); break ;;
      set=*) n=${1#set=} ;;
      mirror=*) mirror=${1#mirror=} ;;
      publish-args=no) publish=() PUBLISH_ARGS='' ;;
      key-env=default) key=(ARCH_REPO_SIGNING_KEY="$private") key_opts=() ;;
      after-signing=*) AFTER_SIGNING=${1#after-signing=} ;;
      *) envs+=("$1") ;;
    esac
    shift
  done
  rm -rf -- "$L/out" "$L/publish-args"
  : >"$IMPORTS"
  : >"$LEAKS"
  : >"$GH_LOG"
  : >"$TAG_LOG"
  : >"$SIGN_LOG"
  : >"$PROV_LOG"
  fakes_resolved
  run=(env "${key[@]}" GH_STATE="$(wd "$world")" GH_TOKEN=test-token "${envs[@]}"
    PATH="$L/fake:$PATH" bash "$tree/bin/promote.sh" --repo "$repo" --set "$n"
    --keys-dir "$keys" --approval "$A/$afile" "${key_opts[@]}" "${publish[@]}"
    --server-root "file://$L/mirrors/$mirror" "${opts[@]}" "$L/out")
  if [ -n "$AFTER_SIGNING" ]; then
    (
      trap '' XFSZ
      exec "${run[@]}"
    ) 2>&1 | cat >"$L/log" || status=$?
  else
    "${run[@]}" >"$L/log" 2>&1 || status=$?
  fi
  verdict "$expected" "$reason" "$status"
}

# only_artifact ID: every Actions artifact the run read is ID, read by ID alone; no listing.
only_artifact() {
  if grep -E 'actions/artifacts([^/0-9]|$)|/artifacts\?|actions/runs/[0-9]+/artifacts' "$GH_LOG" ||
    grep -vqE "actions/artifacts/$1(/zip)?\$" < <(grep -E 'artifacts/[0-9]+' "$GH_LOG"); then
    echo "$CHECK: an artifact other than $1 was looked up" >&2
    exit 1
  fi
}

# --- The fixtures ---
# Arch: base is [extra] for every set below; the others change one thing.
W mirror "$L/mirrors/base"
W mirror "$L/mirrors/kconfig633" kconfig=6.33.0-1
W mirror "$L/mirrors/pw685" plasma-workspace=6.8.5-1
W mirror "$L/mirrors/kirigami633" kirigami=6.33.0-1
W mirror "$L/mirrors/noold" old-lib=-
W mirror "$L/mirrors/nonew" old-lib=- new-lib=-
W mirror "$L/mirrors/noold-nokconfig" old-lib=- kconfig=-
W mirror "$L/mirrors/nokirigami" kirigami=-
W mirror "$L/mirrors/kdeco685" kdecoration=6.8.5-1

# Live set 157, from the fork's v6.8.4-pf1 at K1, Plasma Fusion v0.9.1 at P1 and the recipes R1.
W set "$S/l157" 157 approval=one
W sign-live "$S/l157" "$fpr"
# Candidate 160, a fork update: v6.8.4-pf2 at K2, Plasma Fusion and recipes unchanged.
W set "$S/c160" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2"
# w0: live-157 published and latest; set 160 on candidates, bound by its signed record (artifact
# 41, build run attempt 1); the owner's three tags; the fork commit's lanes passed for 160, an
# older Arch failure superseded. AFILE w0 is the watch's proposal: the newest of each, in the
# reverse of the order promote.sh writes them.
world w0
W live "$(wd w0)" 157 "$S/l157"
W candidate "$(wd w0)" "$S/c160" "$fpr"
W tag "$(wd w0)" "$KW" v6.8.4-pf1 "$K1"
W tag "$(wd w0)" "$KW" v6.8.4-pf2 "$K2"
W tag "$(wd w0)" "$PF" v0.9.1 "$P1"
W status "$(wd w0)" "$KW" "$K2" "$ARCH" failure set=160 age=3
W status "$(wd w0)" "$KW" "$K2" "$ARCH" success set=160 age=1
W status "$(wd w0)" "$KW" "$K2" "$FED" success passed age=2
W afile "$(wd w0)" "$A/w0" "$KW@$K2@$FED" "$KW@$K2@$ARCH"

check_promote_records_the_approving_statuses() {
  CHECK=${FUNCNAME[0]}
  local before
  before=$(sha256sum "$(wd w0)/artifacts/41/archive.zip" "$(wd w0)/assets/900/set-160.json")
  promote 0 '' w0 w0
  python - "$L/out/set.json" "$S/c160/set/set.json" "$A/w0" "$K2" <<'PY' ||
import json
import sys

out, artifact, proposed = (json.load(open(p)) for p in sys.argv[1:4])
kwin = sys.argv[4]
contexts = [(a["commit"], a["context"]) for a in out["approval"]]
assert contexts == [(kwin, "full-profile/arch"), (kwin, "full-profile/fedora")], contexts
assert sorted(map(json.dumps, out["approval"])) == sorted(map(json.dumps, proposed))
assert out["approval"][0]["description"] == "set=160"
out.pop("approval")
assert artifact.pop("approval") == []
assert out == artifact, "set.json changed beyond approval"
PY
    { echo "$CHECK: approval is not exactly the verified statuses" >&2; exit 1; }
  [ "$(sha256sum "$(wd w0)/artifacts/41/archive.zip" "$(wd w0)/assets/900/set-160.json")" = \
    "$before" ] || { echo "$CHECK: the original artifact changed" >&2; exit 1; }
  grep -q -- "--live-baseline" "$SIGN_LOG" || { echo "$CHECK: not signed over live" >&2; exit 1; }
  [ "$(cat "$L/publish-args")" = '--previous 157' ] ||
    { echo "$CHECK: publish arguments are not --previous 157" >&2; exit 1; }
  grep -q '| env: PRIVATE_FIXTURE$' "$SIGN_LOG" ||
    { echo "$CHECK: sign-set.sh did not get the key's variable alone" >&2; exit 1; }
  only_artifact 41
  echo "  OK $CHECK: the newest required statuses, in order; set.json otherwise the artifact's"
}

check_promote_refuses_throwaway_set() {
  CHECK=${FUNCNAME[0]}
  W set "$S/t160" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" signing=throwaway
  world trial w0
  rm "$(wd trial)/assets/900/"*
  W candidate "$(wd trial)" "$S/t160" "$fpr" record=no
  promote 2 'set 160 was built for a throwaway trial' trial w0
  if grep -q 'actions/' "$GH_LOG" || [ -s "$TAG_LOG" ] || [ -s "$PROV_LOG" ]; then
    echo "$CHECK: went on past the throwaway set.json" >&2
    exit 1
  fi
  # Nor does a set built against kde-unstable, a Plasma beta, even with every binding valid.
  W set "$S/b160" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" target=kde-unstable
  world beta w0
  W candidate "$(wd beta)" "$S/b160" "$fpr"
  promote 2 'set 160 is built against kde-unstable' beta w0
  echo "  OK $CHECK: exit 2 from set-160.json alone, before any key; kde-unstable refused too"
}

check_promote_refuses_digest_mismatch() {
  CHECK=${FUNCNAME[0]}
  # The archive is not the bytes the record signed (the metadata still claims them).
  world dz-archive w0
  python - "$(wd dz-archive)/artifacts/41/archive.zip" <<'PY'
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1], "a") as archive:
    archive.comment = b"other bytes"
PY
  promote 7 'differs from the SHA-256 the signed record binds' dz-archive w0
  # A package in the (signed) artifact whose bytes are not set.json's digest: the same .PKGINFO
  # with one more comment line.
  cp -a "$S/c160" "$S/c160-pkg"
  local style=$S/c160-pkg/set/plasma-fusion-style-0.9.1-160-x86_64.pkg.tar.zst
  mkdir "$L/repack"
  bsdtar -xf "$style" -C "$L/repack"
  echo '# repacked' >>"$L/repack/.PKGINFO"
  bsdtar -C "$L/repack" --zstd -cf "$style" .PKGINFO
  world dz-pkg w0
  W candidate "$(wd dz-pkg)" "$S/c160-pkg" "$fpr"
  promote 7 'sha256 differs from set.json' dz-pkg w0
  # The archived database is not the one the record binds.
  world dz-db w0
  printf x >>"$(wd dz-db)/assets/900/set-160.db"
  promote 7 'set-160.db' dz-db w0
  echo "  OK $CHECK: archive, package and database digests, exit 7"
}

check_promote_verifies_the_sets_own_run() {
  CHECK=${FUNCNAME[0]}
  world own-run w0
  W edit "$(wd own-run)/attest.json" run=49000000159
  promote 7 'was attested by run 49000000159, this is run 49000000160' own-run w0
  # A package substituted after the build, with set.json and the signed record made to match it:
  # the build attested the original bytes.
  local style=plasma-fusion-style-0.9.1-160-x86_64.pkg.tar.zst
  cp -a "$S/c160" "$S/c160-sub"
  mkdir "$L/substitute"
  bsdtar -xf "$S/c160-sub/set/$style" -C "$L/substitute"
  echo '# substituted' >>"$L/substitute/.PKGINFO"
  bsdtar -C "$L/substitute" --zstd -cf "$S/c160-sub/set/$style" .PKGINFO
  python - "$S/c160-sub/set" "$style" <<'PY2'
import hashlib
import json
import sys
from pathlib import Path

folder, name = Path(sys.argv[1]), sys.argv[2]
manifest = json.loads((folder / "set.json").read_text())
package = next(p for p in manifest["packages"] if p["file"] == name)
package["sha256"] = hashlib.sha256((folder / name).read_bytes()).hexdigest()
(folder / "set.json").write_text(json.dumps(manifest) + "\n")
PY2
  world substituted w0
  W candidate "$(wd substituted)" "$S/c160-sub" "$fpr" "attest-from=$S/c160"
  promote 7 "provenance is not verified: $style's digest" substituted w0
  grep -Fq "differs from its attestation's" "$L/log" ||
    { echo "$CHECK: not refused by the attested digest" >&2; exit 1; }
  echo "  OK $CHECK: an attestation from another run, a package substituted after the build"
}

check_promote_takes_packages_from_the_build_artifact() {
  CHECK=${FUNCNAME[0]}
  promote 0 '' two-ids w0
  if [ "$(grep -c '/zip$' "$GH_LOG")" != 1 ] ||
    ! grep -qx "api repos/$repo/actions/artifacts/41/zip" "$GH_LOG"; then
    cat "$GH_LOG" >&2
    echo "$CHECK: the package download was not artifacts/41/zip alone" >&2
    exit 1
  fi
  only_artifact 41
  local file
  for file in "$S/c160/set/"*.pkg.tar.zst; do
    [ "$(sha256sum <"$file")" = "$(sha256sum <"$L/out/${file##*/}")" ] ||
      { echo "$CHECK: ${file##*/} is not 41's" >&2; exit 1; }
  done
  echo "  OK $CHECK: only actions/artifacts/41/zip, never 42"
}

check_promote_refuses_an_expired_artifact() {
  CHECK=${FUNCNAME[0]}
  world expired two-ids
  W edit "$(wd expired)/artifacts/41/meta.json" expired=true
  promote 10 'artifact 41 of set 160 has expired' expired w0
  only_artifact 41
  # "Expired" about another artifact or name proves nothing about 41: exit 7, not 10.
  world expired-id two-ids
  W edit "$(wd expired-id)/artifacts/41/meta.json" expired=true id=42
  promote 7 'artifact 41 is not the upload the signed record binds' expired-id w0
  world expired-name two-ids
  W edit "$(wd expired-name)/artifacts/41/meta.json" expired=true 'name="set-161"'
  promote 7 'artifact 41 is not the upload the signed record binds' expired-name w0
  only_artifact 41
  world gone two-ids
  rm "$(wd gone)/artifacts/41/meta.json"
  promote 10 'artifact 41 of set 160 is gone' gone w0
  only_artifact 41
  world gone-zip two-ids
  rm "$(wd gone-zip)/artifacts/41/archive.zip"
  promote 10 'artifact 41 of set 160 is gone' gone-zip w0
  only_artifact 41
  echo "  OK $CHECK: 41 expired, gone or its archive gone (42 available): exit 10; not 41: 7"
}

check_promote_refuses_an_artifact_manifest_mismatch() {
  CHECK=${FUNCNAME[0]}
  # The archive's set.json has one more newline than set-160.json; the record binds both.
  { cat "$S/c160/set/set.json"; echo; } >"$L/set-160-newline.json"
  world ws w0
  W candidate "$(wd ws)" "$S/c160" "$fpr" "zip-set.json=$L/set-160-newline.json"
  promote 7 "the artifact's set.json is not set-160.json" ws w0
  # The archive the record binds holds exactly the set: a member twice, another file, a symlink
  # or a path is refused before anything is unpacked.
  local member i=0
  for member in zip-file=set.json zip-file=notes.txt zip-link=link.pkg.tar.zst \
    zip-file=../up.pkg.tar.zst; do
    i=$((i + 1))
    world "zip-$i" w0
    W candidate "$(wd "zip-$i")" "$S/c160" "$fpr" "$member"
    case $member in
      zip-file=set.json) promote 7 'the artifact lists a file twice' "zip-$i" w0 ;;
      *) promote 7 "the artifact holds '${member#*=}'" "zip-$i" w0 ;;
    esac
  done
  echo "  OK $CHECK: a whitespace difference, a member twice, another file, a link, a path"
}

check_promote_passes_the_runs_attempt() {
  CHECK=${FUNCNAME[0]}
  world attempts w0
  W attempt "$(wd attempts)" 160 2
  promote 0 '' attempts w0
  if ! grep -qx "api repos/$repo/actions/runs/49000000160/attempts/1" "$GH_LOG" ||
    grep -q 'attempts/2' "$GH_LOG" ||
    ! grep -Fq -- '--run-id 49000000160 --exact-attempt --run-attempt 1 ' "$PROV_LOG"; then
    cat "$GH_LOG" "$PROV_LOG" >&2
    echo "$CHECK: did not read attempts/1 and verify exactly attempt 1" >&2
    exit 1
  fi
  world attest2 attempts
  W edit "$(wd attest2)/attest.json" attempt=2
  promote 7 'later attempt (2)' attest2 w0
  world bound2 attempts
  W candidate "$(wd bound2)" "$S/c160" "$fpr" attempt=2
  W edit "$(wd bound2)/attest.json" attempt=1
  promote 7 'attested by attempt 1, expected 2' bound2 w0
  echo "  OK $CHECK: attempts/1 and --exact-attempt --run-attempt 1; attempt 2 refused both ways"
}

check_promote_refuses_tag_on_other_commit() {
  CHECK=${FUNCNAME[0]}
  world tag-kwin-other w0
  W tag "$(wd tag-kwin-other)" "$KW" v6.8.4-pf2 "$K1"
  promote 8 'tag v6.8.4-pf2 is not verified' tag-kwin-other w0
  world tag-pf-other w0
  W tag "$(wd tag-pf-other)" "$PF" v0.9.1 "$P2"
  promote 8 'tag v0.9.1 is not verified' tag-pf-other w0
  echo "  OK $CHECK: the fork's tag and Plasma Fusion's on another commit, exit 8"
}

check_promote_refuses_missing_tag() {
  CHECK=${FUNCNAME[0]}
  world tag-kwin-missing w0
  W tag "$(wd tag-kwin-missing)" "$KW" v6.8.4-pf2 -
  promote 8 'tag v6.8.4-pf2 is not verified' tag-kwin-missing w0
  world tag-pf-missing w0
  W tag "$(wd tag-pf-missing)" "$PF" v0.9.1 -
  promote 8 'tag v0.9.1 is not verified' tag-pf-missing w0
  echo "  OK $CHECK: the fork's tag and Plasma Fusion's missing, exit 8"
}

check_promote_refuses_when_extra_lacks_a_linked_version() {
  CHECK=${FUNCNAME[0]}
  W set "$S/c160-kconfig" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" linked.kconfig=6.33.0
  world kconfig w0
  W candidate "$(wd kconfig)" "$S/c160-kconfig" "$fpr"
  promote 9 'kconfig: set 160 links 6.33.0, [extra] has 6.32.0' kconfig w0
  promote 0 '' kconfig w0 mirror=kconfig633
  echo "  OK $CHECK: kconfig 6.32.0 in [extra] exits 9, 6.33.0 promotes"
}

check_promote_refuses_a_status_gone_or_changed() {
  CHECK=${FUNCNAME[0]}
  local soon old recent
  world st-missing w0
  W unstatus "$(wd st-missing)" "$KW" "$K2" "$FED"
  promote 11 "no $FED status on $KW@$K2" st-missing w0
  world st-failed w0
  W status "$(wd st-failed)" "$KW" "$K2" "$ARCH" failure set=160 age=0.5
  promote 11 "the newest $ARCH on $KW@$K2 is 'failure'" st-failed w0
  world st-set w0
  W status "$(wd st-set)" "$KW" "$K2" "$ARCH" success set=161 age=0.5
  promote 11 "describes 'set=161', not set=160" st-set w0
  world st-url w0
  W restatus "$(wd st-url)" "$KW" "$K2" "$FED" 'target_url="https://example.test/other"'
  promote 11 "differs from the newest status" st-url w0
  world st-time w0
  recent=$(date -u -d '-3 days' +%Y-%m-%dT%H:%M:%SZ)
  W restatus "$(wd st-time)" "$KW" "$K2" "$FED" "created_at=\"$recent\""
  promote 11 "differs from the newest status" st-time w0
  # In the future, or 90 days old: the proposal matches, the time does not.
  soon=$(date -u -d '+1 day' +%Y-%m-%dT%H:%M:%SZ)
  old=$(date -u -d '-90 days' +%Y-%m-%dT%H:%M:%SZ)
  world st-future w0
  W restatus "$(wd st-future)" "$KW" "$K2" "$FED" "created_at=\"$soon\""
  W afile "$(wd st-future)" "$A/st-future" "$KW@$K2@$ARCH" "$KW@$K2@$FED"
  promote 11 "is in the future" st-future st-future
  world st-old w0
  W restatus "$(wd st-old)" "$KW" "$K2" "$FED" "created_at=\"$old\""
  W afile "$(wd st-old)" "$A/st-old" "$KW@$K2@$ARCH" "$KW@$K2@$FED"
  promote 11 "is 90 days old or older" st-old st-old
  # A list that is not newest first, as GitHub promises, is not read past its first entry.
  world st-order w0
  python - "$(wd st-order)/statuses/$KW/$K2.json" <<'PY2'
import json
import sys

path = sys.argv[1]
listing = json.load(open(path))
listing.insert(0, listing.pop())  # the oldest, an Arch failure, first
open(path, "w").write(json.dumps(listing))
PY2
  promote 11 "the $ARCH on $KW@$K2 statuses are not listed newest first" st-order w0
  # The status API failing.
  world st-api w0
  printf '%s\n' "repos/$KW/commits/$K2/statuses\\?per_page=100 500" >"$(wd st-api)/fail"
  promote 11 'gh api failed' st-api w0
  # A status that turns 90 days old while the set is checked: its age is taken right before the
  # statuses are read. The probe shim waits 6 s; the Fedora status is 90 days less 3 s old as the
  # run starts.
  world st-turns w0
  W restatus "$(wd st-turns)" "$KW" "$K2" "$FED" \
    "created_at=\"$(date -u -d "@$(($(date +%s) - 90 * 86400 + 3))" +%Y-%m-%dT%H:%M:%SZ)\""
  W afile "$(wd st-turns)" "$A/st-turns" "$KW@$K2@$ARCH" "$KW@$K2@$FED"
  promote 11 "is 90 days old or older" st-turns st-turns PROBE_DELAY=6
  # 89 days still approves.
  world st-89 w0
  W restatus "$(wd st-89)" "$KW" "$K2" "$FED" \
    "created_at=\"$(date -u -d '-89 days' +%Y-%m-%dT%H:%M:%SZ)\""
  W afile "$(wd st-89)" "$A/st-89" "$KW@$K2@$ARCH" "$KW@$K2@$FED"
  promote 0 '' st-89 st-89
  echo "  OK $CHECK: missing, failed, another set, changed URL or time, future, 90 days, API: 11"
}

check_promote_requires_signed_artifact_identity() {
  CHECK=${FUNCNAME[0]}
  local name record i=0
  # refuse NAME REASON: exit 7 without falling back to another artifact.
  refuse() {
    promote 7 "$2" "$1" w0
    only_artifact 41
  }
  world id-no-record w0
  rm "$(wd id-no-record)/assets/900/artifact-160.json"
  refuse id-no-record 'candidates has no artifact-160.json'
  world id-no-sig w0
  rm "$(wd id-no-sig)/assets/900/artifact-160.json.sig"
  refuse id-no-sig 'candidates has no artifact-160.json.sig'
  world id-twice w0
  cp "$(wd id-twice)/assets/900/artifact-160.json" "$(wd id-twice)/assets/900/artifact-160.json#2"
  refuse id-twice 'candidates lists artifact-160.json twice'
  # Another set's signed record, and this record signed by another key.
  world id-other-set w0
  record=$(wd id-other-set)/assets/900/artifact-160.json
  cp "$record" "$L/artifact-161.json"
  W edit "$L/artifact-161.json" set=161
  W sign "$L/artifact-161.json" "$fpr"
  cp "$L/artifact-161.json.sig" "$record.sig"
  refuse id-other-set 'artifact-160.json: not one good signature'
  world id-other-key w0
  record=$(wd id-other-key)/assets/900/artifact-160.json
  W sign "$record" "$other"
  refuse id-other-key 'artifact-160.json: not one good signature'
  # The snapshots the record binds.
  world id-snapshot w0
  W edit "$(wd id-snapshot)/assets/900/set-160.json" 'built_at="2026-12-11T06:00:01Z"'
  refuse id-snapshot 'set-160.json is not the snapshot the signed record binds'
  # What the API says about artifact 41 and its run attempt.
  for name in 'id=42' 'name="set-161"' 'digest="sha256:00"' 'workflow_run.id=49000000159' \
    'workflow_run.head_sha="ffffffffffffffffffffffffffffffffffffffff"' \
    'workflow_run.head_branch="other"' 'workflow_run.head_repository_id=7' 'expired=null'; do
    i=$((i + 1))
    world "id-meta-$i" w0
    W edit "$(wd "id-meta-$i")/artifacts/41/meta.json" "$name"
    refuse "id-meta-$i" 'artifact 41 is not the upload the signed record binds'
  done
  for name in 'run_attempt=2' 'id=49000000159' 'run_number=61' 'path=".github/workflows/x.yml"' \
    'head_branch="other"' 'head_sha="ffffffffffffffffffffffffffffffffffffffff"' \
    'event="push"' 'repository.full_name="other/repo"' 'repository.id=7'; do
    i=$((i + 1))
    world "id-run-$i" w0
    W edit "$(wd "id-run-$i")/runs/49000000160/1.json" "$name"
    refuse "id-run-$i" 'attempt 1 of run 49000000160 is not the build of set 160'
  done
  # The signed record itself, re-signed: other values, types, fields or form. EDIT|REASON.
  local n=artifact-160.json not="the signed request is not set 160"
  for name in "run_attempt=\"1\"|$n: run_attempt is not a positive integer" \
    "run_attempt=true|$n: run_attempt is not a positive integer" \
    "set=160.0|$n: set is not a positive integer" "artifact_id=0|$n: artifact_id is not" \
    "set=161|binds $repo set 161, not $repo set 160" "repository=\"o/r\"|binds o/r set 160" \
    "extra=1|$n does not hold exactly the signed record's fields" \
    "inputs.extra=\"x\"|unknown inputs ['extra']" "inputs.kind=1|not string inputs" \
    "inputs.live_set=\"157\"|$not: live_set" "inputs.kind=\"rebuild\"|$not: kind" \
    "inputs.signing=\"throwaway\"|$not: kind" "inputs.target=\"kde-unstable\"|$not: kind" \
    "inputs.kwin_commit=\"$(printf 'f%.0s' {1..40})\"|$not: sources" \
    "run_id=49000000159|set-160.json's run_url is not the signed record's run" \
    "head_sha=\"FFFF\"|$n: head_sha is malformed" \
    "signed_files_sha256.x=\"00\"|$n: signed_files_sha256 is malformed" \
    "signed_files_sha256.x=\"$(printf '0%.0s' {1..64})\"|$n does not bind exactly set 160's"; do
    i=$((i + 1))
    world "id-record-$i" w0
    record=$(wd "id-record-$i")/assets/900/artifact-160.json
    W edit "$record" "${name%%|*}"
    W sign "$record" "$fpr"
    refuse "id-record-$i" "${name#*|}"
  done
  world id-record-form w0
  record=$(wd id-record-form)/assets/900/artifact-160.json
  python -c 'import json, sys; p = sys.argv[1]; d = json.load(open(p))
open(p, "w").write(json.dumps(d, indent=4, sort_keys=True) + "\n")' "$record"
  W sign "$record" "$fpr"
  refuse id-record-form 'artifact-160.json is not in its canonical form'
  # The API failing after the watch's decision proves nothing about expiry: exit 7, not 10.
  for name in "actions/artifacts/41 500|reading artifact 41 failed (HTTP 500)" \
    "actions/runs/49000000160/attempts/1 502|reading attempt 1 of run 49000000160 failed" \
    "actions/artifacts/41/zip 500|downloading artifact 41 failed (HTTP 500)" \
    "releases/tags/candidates 503|gh api failed"; do
    i=$((i + 1))
    world "id-api-$i" w0
    printf '%s\n' "repos/$repo/${name%%|*}" >"$(wd "id-api-$i")/fail"
    refuse "id-api-$i" "${name#*|}"
  done
  echo "  OK $CHECK: record, signature, snapshots, artifact, run attempt, API errors: exit 7"
}

check_promote_requires_bound_pf_tag() {
  CHECK=${FUNCNAME[0]}
  # A legacy null: no pf_tag in the record or the manifest, though the owner has tagged v0.9.1.
  W set "$S/c160-null" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" pf_tag=null
  world pf-null w0
  W candidate "$(wd pf-null)" "$S/c160-null" "$fpr"
  promote 7 'the signed request names no pf_tag' pf-null w0
  world pf-blank pf-null
  W edit "$(wd pf-blank)/assets/900/artifact-160.json" 'inputs.pf_tag=""'
  W sign "$(wd pf-blank)/assets/900/artifact-160.json" "$fpr"
  promote 7 'the signed request names no pf_tag' pf-blank w0
  # A tag in the manifest the record does not carry.
  world pf-unbound w0
  W candidate "$(wd pf-unbound)" "$S/c160" "$fpr" inputs.pf_tag=-
  promote 7 'the signed request names no pf_tag' pf-unbound w0
  # Another name than v<pkgver> of the static PKGBUILD at the Plasma Fusion commit.
  W set "$S/c160-090" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" pf_tag=v0.9.0
  world pf-other w0
  W candidate "$(wd pf-other)" "$S/c160-090" "$fpr"
  promote 7 "pf_tag v0.9.0 is not v0.9.1" pf-other w0
  # The intended name, recorded before tagging: refused until the owner tags that commit.
  world pf-later w0
  W tag "$(wd pf-later)" "$PF" v0.9.1 -
  promote 8 'tag v0.9.1 is not verified' pf-later w0
  W tag "$(wd pf-later)" "$PF" v0.9.1 "$P1"
  promote 0 '' pf-later w0
  echo "  OK $CHECK: null, blank, unbound or other names refused; the intended tag once signed"
}

check_promote_rechecks_unlinked_requirements() {
  CHECK=${FUNCNAME[0]}
  # Built for Plasma 6.8.5, eligible; then [extra]'s plasma-workspace, which it does not link, is
  # 6.8.4. It still resolves and every link matches.
  W set "$S/c160-685" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" plasma=6.8.5
  world p685 w0
  W candidate "$(wd p685)" "$S/c160-685" "$fpr"
  promote 0 '' p685 w0 mirror=pw685
  promote 2 'plasma-workspace 6.8.4 is older than set 160' p685 w0
  # An exact row of C's own table (its own recipes commit) for kirigami, which it does not link,
  # and which live's table does not name: kirigami moves.
  sed 's/^copytext\tkf\tki18n\tignore$/copytext\tkf\tkirigami\texact/' tests/fixtures/records.tsv \
    >"$L/records-r2.tsv"
  grep -q kirigami "$L/records-r2.tsv"
  W set "$S/c160-r2" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" "recipes_commit=$R2"
  world own-table w0
  W candidate "$(wd own-table)" "$S/c160-r2" "$fpr" "records=$L/records-r2.tsv"
  W status "$(wd own-table)" "$PF" "$R2" "$ARCH" success set=160
  W afile "$(wd own-table)" "$A/own-table" "$KW@$K2@$ARCH" "$KW@$K2@$FED" "$PF@$R2@$ARCH"
  promote 0 '' own-table own-table
  promote 2 'copytext kf 6.32.0, [extra] has 6.33.0' own-table own-table mirror=kirigami633
  # A probe row missing.
  promote 2 'arch-versions.sh did not answer once for each name' w0 w0 DROP_ROW=plasma-workspace
  # C's archived set-160.db fails, though the current alias, another set, resolves.
  W set "$S/c160-broken" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" mutation=unresolvable
  world archived w0
  W candidate "$(wd archived)" "$S/c160-broken" "$fpr"
  cp "$(wd w0)/assets/900/set-160.db" "$(wd archived)/assets/900/plasma-fusion-full-candidates.db"
  cp "$S/c160/set/set.json" "$(wd archived)/assets/900/current-plasma-fusion-full-candidates.json"
  promote 2 'set 160 does not resolve against [extra] from set-160.db' archived w0
  # set-160.db, bound by the record, that does not list set 160's packages.
  world db-other w0
  W candidate "$(wd db-other)" "$S/c160" "$fpr" "db-from=$S/l157"
  promote 7 "set-160.db does not list exactly set 160's packages" db-other w0
  # A name C's own table needs, absent from [extra].
  promote 2 '[extra] lacks kirigami, which set 160 needs' own-table own-table mirror=nokirigami
  # Live recovers before the promotion, unchanged commits and tags: dep's old-lib is back.
  promote 2 'nothing to promote' dep dep
  echo "  OK $CHECK: plasma-workspace, C's own exact row, a missing row, set-160.db, live recovered"
}

check_promote_replaces_missing_live_dependency() {
  CHECK=${FUNCNAME[0]}
  # Arch dropped old-lib (noold), which only live needs; set 160, from live's commits and tags,
  # uses new-lib.
  promote 0 '' dep dep mirror=noold
  promote 2 'set 160 does not resolve' dep dep mirror=nonew
  promote 9 'kconfig: set 160 links 6.32.0, [extra] has none' dep dep mirror=noold-nokconfig
  promote 2 'arch-versions.sh did not answer once for each name' dep dep mirror=noold \
    DROP_ROW=old-lib
  promote 2 'arch-versions.sh: an unexpected answer for old-lib' dep dep mirror=noold \
    MANGLE_ROW=old-lib
  promote 2 'resolve.sh failed' dep dep mirror=noold FAIL_RESOLVE=/live-db
  echo "  OK $CHECK: promotes; new-lib gone, kconfig gone, old-lib row missing or bad, live error"
}

check_promote_requires_complete_approval() {
  CHECK=${FUNCNAME[0]}
  local keys_all i k r c x
  # The first promotion: no live release, three distinct commits, all new.
  W set "$S/f160" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" "pf_commit=$P2" "recipes_commit=$R2"
  world first
  W candidate "$(wd first)" "$S/f160" "$fpr"
  W tag "$(wd first)" "$KW" v6.8.4-pf2 "$K2"
  W tag "$(wd first)" "$PF" v0.9.1 "$P2"
  W status "$(wd first)" "$KW" "$K2" "$ARCH" success set=160
  W status "$(wd first)" "$KW" "$K2" "$FED" success passed
  W status "$(wd first)" "$PF" "$P2" "$ARCH" success set=160
  W status "$(wd first)" "$PF" "$P2" "$FED" success passed
  W status "$(wd first)" "$PF" "$R2" "$ARCH" success set=160
  W status "$(wd first)" "$PF" "$R2" "$FED" success passed
  keys_all=("$KW@$K2@$ARCH" "$KW@$K2@$FED" "$PF@$P2@$ARCH" "$PF@$P2@$FED" "$PF@$R2@$ARCH")
  W afile "$(wd first)" "$A/first" "${keys_all[@]}"
  # R45: the owner's selection is approval evidence: missing or another set exits 11.
  promote 11 'the first promotion needs the owner' first first
  promote 11 'the first promotion needs the owner' first first -- --first-promote 159
  promote 0 '' first first -- --first-promote 160
  grep -q -- '--first ' "$SIGN_LOG" || { echo "$CHECK: not signed as the first" >&2; exit 1; }
  [ "$(cat "$L/publish-args")" = --first ] ||
    { echo "$CHECK: publish arguments are not --first" >&2; exit 1; }
  # Absence of live that cannot be confirmed is no approval error: exit 2. The listing or
  # releases/latest fails, before the checks or at the re-read after them.
  world first-nolist first
  printf '%s\n' "repos/$repo/releases\\?per_page=100 500" >"$(wd first-nolist)/fail"
  promote 2 'gh api failed' first-nolist first -- --first-promote 160
  world first-nolatest first
  printf '%s\n' "repos/$repo/releases/latest 500" >"$(wd first-nolatest)/fail"
  promote 2 'gh api failed' first-nolatest first -- --first-promote 160
  for k in first-nolist first-nolatest; do
    promote 2 'gh api failed' first first "GH_STATE_LATER=$(wd "$k")" -- --first-promote 160
    grep -q '/statuses' "$GH_LOG" || { echo "$CHECK: $k failed before the re-read" >&2; exit 1; }
  done
  echo '[]' >"$A/empty"
  promote 11 'empty' first empty -- --first-promote 160
  for i in 0 1 2 3 4; do
    k=("${keys_all[@]}")
    unset "k[$i]"
    W afile "$(wd first)" "$A/first-$i" "${k[@]}"
    IFS=@ read -r r c x <<<"${keys_all[$i]}"
    promote 11 "lacks $x on $r@$c" first "first-$i" -- --first-promote 160
  done
  W afile "$(wd first)" "$A/first-dup" "${keys_all[@]}" "dup:$KW@$K2@$ARCH"
  promote 11 'twice' first first-dup -- --first-promote 160
  W afile "$(wd first)" "$A/first-extra" "${keys_all[@]}" "$PF@$R2@$FED"
  promote 11 'not required' first first-extra -- --first-promote 160
  world first-latest first
  W release "$(wd first-latest)" 5 v1.0 latest
  promote 2 "another release is GitHub's latest" first-latest first -- --first-promote 160
  world first-live first
  W live "$(wd first-live)" 157 "$S/l157"
  promote 11 'live set 157 exists' first-live first -- --first-promote 160
  # Changed recipes only: Arch on the recipes commit and (R43) on the fork commit.
  W set "$S/r160" 160 "recipes_commit=$R2"
  world recipes
  W live "$(wd recipes)" 157 "$S/l157"
  W candidate "$(wd recipes)" "$S/r160" "$fpr"
  W tag "$(wd recipes)" "$KW" v6.8.4-pf1 "$K1"
  W tag "$(wd recipes)" "$PF" v0.9.1 "$P1"
  W status "$(wd recipes)" "$KW" "$K1" "$ARCH" success set=160
  W status "$(wd recipes)" "$PF" "$R2" "$ARCH" success set=160
  W afile "$(wd recipes)" "$A/recipes" "$KW@$K1@$ARCH" "$PF@$R2@$ARCH"
  promote 0 '' recipes recipes
  W afile "$(wd recipes)" "$A/recipes-only" "$PF@$R2@$ARCH"
  promote 11 "lacks $ARCH on $KW@$K1" recipes recipes-only
  W afile "$(wd recipes)" "$A/recipes-fork" "$KW@$K1@$ARCH"
  promote 11 "lacks $ARCH on $PF@$R2" recipes recipes-fork
  # R43: a candidate lacking only the fork commit's Arch status is refused.
  world recipes-nofork recipes
  W unstatus "$(wd recipes-nofork)" "$KW" "$K1" "$ARCH"
  promote 11 "no $ARCH status on $KW@$K1" recipes-nofork recipes-only
  # Changed Plasma Fusion only: both lanes on it, and Arch on the fork commit.
  W set "$S/p160" 160 "pf_commit=$P2"
  world pfonly
  W live "$(wd pfonly)" 157 "$S/l157"
  W candidate "$(wd pfonly)" "$S/p160" "$fpr"
  W tag "$(wd pfonly)" "$KW" v6.8.4-pf1 "$K1"
  W tag "$(wd pfonly)" "$PF" v0.9.1 "$P2"
  W status "$(wd pfonly)" "$KW" "$K1" "$ARCH" success set=160
  W status "$(wd pfonly)" "$PF" "$P2" "$ARCH" success set=160
  W status "$(wd pfonly)" "$PF" "$P2" "$FED" success passed
  W afile "$(wd pfonly)" "$A/pfonly" "$KW@$K1@$ARCH" "$PF@$P2@$ARCH" "$PF@$P2@$FED"
  promote 0 '' pfonly pfonly
  W afile "$(wd pfonly)" "$A/pfonly-nofork" "$PF@$P2@$ARCH" "$PF@$P2@$FED"
  promote 11 "lacks $ARCH on $KW@$K1" pfonly pfonly-nofork
  # Changed fork only (w0): both lanes on the fork commit; each omission refused.
  W afile "$(wd w0)" "$A/w0-arch" "$KW@$K2@$ARCH"
  promote 11 "lacks $FED on $KW@$K2" w0 w0-arch
  W afile "$(wd w0)" "$A/w0-fed" "$KW@$K2@$FED"
  promote 11 "lacks $ARCH on $KW@$K2" w0 w0-fed
  # Unchanged commits and tags (dep): the fork commit's Arch result alone; more is extra.
  W status "$(wd dep)" "$KW" "$K1" "$FED" success passed
  W afile "$(wd dep)" "$A/dep-extra" "$KW@$K1@$ARCH" "$KW@$K1@$FED"
  promote 11 'not required' dep dep-extra mirror=noold
  # Live changes after the watch decided (moved): live-158, from another Plasma Fusion commit,
  # makes 160's P1 new, so the proposal made against live 157 is incomplete.
  promote 11 "no $ARCH status on $PF@$P1" moved w0
  echo "  OK $CHECK: first set, recipes only, Plasma Fusion only, fork only, unchanged, moved live"
}

check_promote_rechecks_fork_release() {
  CHECK=${FUNCNAME[0]}
  # 6.8.5.pf2-160 over healthy 6.8.5.pf1-157, all three commits identical.
  W set "$S/fr157" 157 approval=one kwin_tag=v6.8.5-pf1
  W sign-live "$S/fr157" "$fpr"
  W set "$S/fr160" 160 kwin_tag=v6.8.5-pf2
  world fork
  W live "$(wd fork)" 157 "$S/fr157"
  W candidate "$(wd fork)" "$S/fr160" "$fpr"
  W tag "$(wd fork)" "$KW" v6.8.5-pf1 "$K1"
  W tag "$(wd fork)" "$KW" v6.8.5-pf2 "$K1"
  W tag "$(wd fork)" "$PF" v0.9.1 "$P1"
  W status "$(wd fork)" "$KW" "$K1" "$ARCH" success set=160
  W status "$(wd fork)" "$KW" "$K1" "$FED" success passed
  W afile "$(wd fork)" "$A/fork" "$KW@$K1@$ARCH" "$KW@$K1@$FED"
  W afile "$(wd fork)" "$A/fork-arch" "$KW@$K1@$ARCH"
  promote 0 '' fork fork
  promote 11 "lacks $FED on $KW@$K1" fork fork-arch
  world fork-nofed fork
  W unstatus "$(wd fork-nofed)" "$KW" "$K1" "$FED"
  promote 11 "no $FED status on $KW@$K1" fork-nofed fork
  world fork-157 fork
  W status "$(wd fork-157)" "$KW" "$K1" "$ARCH" success set=157 age=0.5
  promote 11 "describes 'set=157', not set=160" fork-157 fork
  world fork-tag fork
  W tag "$(wd fork-tag)" "$KW" v6.8.5-pf2 "$K2"
  promote 8 'tag v6.8.5-pf2 is not verified' fork-tag fork
  world fork-commit fork
  W edit "$(wd fork-commit)/assets/900/artifact-160.json" "inputs.kwin_commit=\"$K2\""
  W sign "$(wd fork-commit)/assets/900/artifact-160.json" "$fpr"
  promote 7 'the signed request is not set 160' fork-commit fork
  W set "$S/fr160-pkg" 160 kwin_tag=v6.8.5-pf2 mutation=wrong-rel
  world fork-pkg fork
  W candidate "$(wd fork-pkg)" "$S/fr160-pkg" "$fpr"
  promote 7 '.PKGINFO pkgver must be' fork-pkg fork
  # A version vercmp calls equal to live's, under another tag text.
  W set "$S/fr160-05" 160 kwin_tag=v6.8.05-pf1
  world fork-05 fork
  W candidate "$(wd fork-05)" "$S/fr160-05" "$fpr"
  W tag "$(wd fork-05)" "$KW" v6.8.05-pf1 "$K1"
  promote 2 "its fork tag v6.8.05-pf1 is not live's v6.8.5-pf1" fork-05 fork
  # Live is already newer than the candidate.
  W set "$S/fr161" 161 approval=one kwin_tag=v6.8.5-pf1
  W sign-live "$S/fr161" "$fpr"
  world fork-161 fork
  W live "$(wd fork-161)" 161 "$S/fr161"
  promote 2 'set 160 is not newer than live set 161' fork-161 fork
  # After the watch approved, live moved to set 159: healthy pf2 (the same release), or pf3.
  W set "$S/fr159" 159 approval=one kwin_tag=v6.8.5-pf2
  W sign-live "$S/fr159" "$fpr"
  world fork-159 fork
  W live "$(wd fork-159)" 159 "$S/fr159"
  promote 2 'nothing to promote' fork-159 fork-arch
  promote 2 'nothing to promote' fork-159 fork
  W set "$S/fr159-pf3" 159 approval=one kwin_tag=v6.8.5-pf3
  W sign-live "$S/fr159-pf3" "$fpr"
  world fork-pf3 fork
  W live "$(wd fork-pf3)" 159 "$S/fr159-pf3"
  promote 2 'is older than live' fork-pf3 fork
  W set "$S/fr159-broken" 159 approval=one kwin_tag=v6.8.5-pf3 \
    depends=plasma-fusion-style:old-lib linked.old-lib=1.0
  W sign-live "$S/fr159-broken" "$fpr"
  world fork-broken fork
  W live "$(wd fork-broken)" 159 "$S/fr159-broken"
  promote 2 'is older than live' fork-broken fork mirror=noold
  echo "  OK $CHECK: pf2 over pf1 at one commit; lanes, set, tag, commit, package; live 159 refuses"
}

check_promote_promotes_for_stale_live_records() {
  CHECK=${FUNCNAME[0]}
  # [extra] moved kdecoration to 6.8.5: live still resolves (the series holds), but its exact
  # decoration record is stale. Set 160, live's commits and tags relinked against 6.8.5, may
  # replace it for that reason alone.
  W set "$S/c160-rec" 160 linked.kdecoration=6.8.5 record.decoration.kdecoration=6.8.5
  world recmove
  W live "$(wd recmove)" 157 "$S/l157"
  W candidate "$(wd recmove)" "$S/c160-rec" "$fpr"
  W tag "$(wd recmove)" "$KW" v6.8.4-pf1 "$K1"
  W tag "$(wd recmove)" "$PF" v0.9.1 "$P1"
  W status "$(wd recmove)" "$KW" "$K1" "$ARCH" success set=160
  W afile "$(wd recmove)" "$A/recmove" "$KW@$K1@$ARCH"
  promote 0 '' recmove recmove mirror=kdeco685
  grep -Fq "live set 157's records are stale: decoration kdecoration" "$L/log" ||
    { echo "$CHECK: not promoted for live's stale record" >&2; exit 1; }
  promote 9 'kdecoration: set 160 links 6.8.5, [extra] has 6.8.4' recmove recmove
  echo "  OK $CHECK: stale live records alone justify a same-source set; [extra] behind waits"
}

check_promote_checks_the_image_at_the_build_commit() {
  CHECK=${FUNCNAME[0]}
  # image.ref has moved on since the build: the build commit's pin still decides. The tree's pin
  # is restored however the check ends (it runs in its own subshell).
  cp "$tree/image.ref" "$L/image.ref.orig"
  trap 'cp "$L/image.ref.orig" "$tree/image.ref"' EXIT
  echo "docker.io/library/archlinux@sha256:$(printf 'e%.0s' {1..64})" >"$tree/image.ref"
  promote 0 '' w0 w0
  cp "$L/image.ref.orig" "$tree/image.ref"
  world image-other w0
  echo "docker.io/library/archlinux@sha256:$(printf 'd%.0s' {1..64})" \
    >"$(wd image-other)/contents/$repo/$HEAD/image.ref"
  promote 7 'set.json image differs from image.ref at the workflow commit' image-other w0
  echo "  OK $CHECK: a moved image.ref promotes; another pin at the build commit, exit 7"
}

check_promote_rechecks_live_before_signing() {
  CHECK=${FUNCNAME[0]}
  local status
  # Live changes between the eligibility check and the last read before signing.
  promote 2 'live changed while set 160 was checked' w0 w0 "GH_STATE_LATER=$(wd moved)"
  world w0-nolist w0
  printf '%s\n' "repos/$repo/releases\\?per_page=100 500" >"$(wd w0-nolist)/fail"
  promote 2 'gh api failed' w0 w0 "GH_STATE_LATER=$(wd w0-nolist)"
  # ARCH_REPO_SIGNING_KEY beside the named variable: no checking process sees either, and
  # sign-set.sh gets only the named one.
  promote 0 '' w0 w0 ARCH_REPO_SIGNING_KEY=another-secret
  grep -q '| env: PRIVATE_FIXTURE$' "$SIGN_LOG" ||
    { echo "$CHECK: sign-set.sh got another key variable" >&2; exit 1; }
  # The default variable: the key in ARCH_REPO_SIGNING_KEY reaches sign-set.sh alone.
  promote 0 '' w0 w0 key-env=default
  grep -q -- '--key-env ARCH_REPO_SIGNING_KEY .*| env: ARCH_REPO_SIGNING_KEY$' "$SIGN_LOG" ||
    { echo "$CHECK: sign-set.sh did not get ARCH_REPO_SIGNING_KEY" >&2; exit 1; }
  # Without --publish-args, nothing is written.
  promote 0 '' w0 w0 publish-args=no
  # No token reaches sign-set.sh, whatever its name or case (verdict checks every promotion).
  promote 0 '' w0 w0 GITHUB_TOKEN=test-github GH_ENTERPRISE_TOKEN=x ACTIONS_RUNTIME_TOKEN=y \
    ci_token=z
  # The publish arguments cannot be written once set 160 is signed: exit 2, OUTDIR signed but not
  # to be published, and no publish-args file, not even an empty (WRITE_LIMIT=0) or truncated
  # (WRITE_LIMIT=1) one. A file that appears meanwhile is never replaced.
  promote 2 'set 160 is signed in' w0 w0 after-signing=none WRITE_LIMIT=0
  grep -Fq 'do not publish it' "$L/log" || { echo "$CHECK: no warning" >&2; exit 1; }
  promote 2 'do not publish it' w0 w0 after-signing=none WRITE_LIMIT=1
  promote 2 'do not publish it' w0 w0 after-signing='--first written meanwhile' \
    ARGS_APPEAR='--first written meanwhile'
  # Usage errors stop before anything runs: a bad variable name, an existing output.
  # R46: the publish-args file must be new and outside OUTDIR, in a directory that exists and
  # that promote.sh can write to: root-only is mode 555, and promote.sh runs as root without
  # CAP_DAC_OVERRIDE, which would let root write anyway.
  echo keep >"$L/args-exists"
  PUBLISH_ARGS=''
  AFTER_SIGNING=''
  mkdir -p "$L/root-only"
  chmod 555 "$L/root-only"
  local where file as
  for where in missing file root-only; do
    as=()
    case $where in
      missing) file=$L/no-such-dir/args ;;
      file) file=$L/args-exists/args ;;
      root-only)
        file=$L/root-only/args
        as=(setpriv --bounding-set '-dac_override,-dac_read_search')
        ;;
    esac
    status=0
    rm -rf -- "$L/out" "$L/publish-args"
    : >"$IMPORTS"
    : >"$LEAKS"
    : >"$GH_LOG"
    : >"$SIGN_LOG"
    "${as[@]}" env PRIVATE_FIXTURE="$private" GH_STATE="$(wd w0)" PATH="$L/fake:$PATH" \
      bash "$tree/bin/promote.sh" --repo "$repo" --set 160 --keys-dir "$keys" \
      --approval "$A/w0" --key-env PRIVATE_FIXTURE --publish-args "$file" "$L/out" \
      >"$L/log" 2>&1 || status=$?
    verdict 2 "the publish-args file's directory must exist and be writable" "$status"
    [ ! -s "$GH_LOG" ] || { echo "$CHECK: a usage error reached gh" >&2; exit 1; }
  done
  # Each with its reason (R49(1)): a file inside OUTDIR is refused by the directory check, since
  # OUTDIR must not exist yet; the containment check is what refuses OUTDIR itself.
  local usage=(
    "--key-env NOT-A-NAME $L/out" 'invalid key environment variable'
    "--key-env PRIVATE_FIXTURE $L/sets" 'output path already exists'
    "--bogus x $L/out" 'unknown option --bogus'
    "--set 161 $L/out" '--set given twice'
    "--publish-args $L/out/args $L/out" "the publish-args file's directory must exist"
    "--publish-args $L/out $L/out" 'the publish-args file must be outside OUTDIR'
    "--publish-args $L/args-exists $L/out" 'the publish-args file already exists'
    "--publish-args $L/x/../out/args $L/out" "the publish-args file's directory must exist"
  )
  local i reason
  for ((i = 0; i < ${#usage[@]}; i += 2)); do
    args=${usage[i]} reason=${usage[i + 1]}
    status=0
    rm -rf -- "$L/out" "$L/publish-args"
    : >"$IMPORTS"
    : >"$LEAKS"
    : >"$GH_LOG"
    : >"$SIGN_LOG"
    # shellcheck disable=SC2086 # the words of args, none with a space
    env PRIVATE_FIXTURE="$private" GH_STATE="$(wd w0)" PATH="$L/fake:$PATH" \
      bash "$tree/bin/promote.sh" --repo "$repo" --set 160 --keys-dir "$keys" \
      --approval "$A/w0" $args >"$L/log" 2>&1 || status=$?
    verdict 2 "$reason" "$status"
    [ ! -s "$GH_LOG" ] || { echo "$CHECK: a usage error reached gh" >&2; exit 1; }
  done
  [ "$(cat "$L/args-exists")" = keep ] || { echo "$CHECK: an existing file changed" >&2; exit 1; }
  PATH="$L/fake:$PATH" bash "$tree/bin/promote.sh" --help >"$L/log" 2>&1
  grep -q '^  11  the approval evidence' "$L/log" || { echo "$CHECK: --help" >&2; exit 1; }
  echo "  OK $CHECK: live changing or unreadable refused; key and token variables; publish-args" \
    "written whole or not at all; usage"
}

# The world of a missing live dependency (check_promote_replaces_missing_live_dependency): live 157
# needs old-lib; set 160, from live's commits and tags, needs new-lib; the fork commit's Arch lane
# passed for 160.
W set "$S/l157-old" 157 approval=one depends=plasma-fusion-style:old-lib linked.old-lib=1.0
W sign-live "$S/l157-old" "$fpr"
W set "$S/c160-new" 160 depends=plasma-fusion-style:new-lib linked.new-lib=1.0
world dep
W live "$(wd dep)" 157 "$S/l157-old"
W candidate "$(wd dep)" "$S/c160-new" "$fpr"
W tag "$(wd dep)" "$KW" v6.8.4-pf1 "$K1"
W tag "$(wd dep)" "$PF" v0.9.1 "$P1"
W status "$(wd dep)" "$KW" "$K1" "$ARCH" success set=160
W afile "$(wd dep)" "$A/dep" "$KW@$K1@$ARCH"
# two-ids: the API also offers set-160 as artifact 42, with other bytes, and the run has a later
# attempt.
W set "$S/c160-b" 160 kwin_tag=v6.8.4-pf2 "kwin_commit=$K2" linked.wayland=1.26.1
world two-ids w0
W artifact "$(wd two-ids)" "$S/c160-b" 42
W attempt "$(wd two-ids)" 160 2
# moved: w0 after live-158, from another Plasma Fusion commit (P3), was published.
W set "$S/l158" 158 approval=one "pf_commit=$P3"
W sign-live "$S/l158" "$fpr"
world moved w0
W live "$(wd moved)" 158 "$S/l158"

checks=(
  check_promote_records_the_approving_statuses
  check_promote_refuses_throwaway_set
  check_promote_refuses_digest_mismatch
  check_promote_verifies_the_sets_own_run
  check_promote_takes_packages_from_the_build_artifact
  check_promote_refuses_an_expired_artifact
  check_promote_refuses_an_artifact_manifest_mismatch
  check_promote_passes_the_runs_attempt
  check_promote_refuses_tag_on_other_commit
  check_promote_refuses_missing_tag
  check_promote_refuses_when_extra_lacks_a_linked_version
  check_promote_refuses_a_status_gone_or_changed
  check_promote_requires_signed_artifact_identity
  check_promote_requires_bound_pf_tag
  check_promote_replaces_missing_live_dependency
  check_promote_rechecks_unlinked_requirements
  check_promote_requires_complete_approval
  check_promote_rechecks_fork_release
  check_promote_promotes_for_stale_live_records
  check_promote_checks_the_image_at_the_build_commit
  check_promote_rechecks_live_before_signing
)
if [ $# -gt 0 ]; then checks=("$@"); fi
# Each check in a subshell with errexit: one failure does not hide the others. (A subshell after
# || would run with errexit ignored, letting a failed fixture step pass unnoticed.)
failed=()
for check in "${checks[@]}"; do
  set +e
  (
    set -e
    "$check"
  )
  status=$?
  set -e
  [ "$status" = 0 ] || failed+=("$check")
done
echo "promote checks: ${#checks[@]}, failed: ${#failed[@]}${failed[*]:+ (${failed[*]})}"
[ "${#failed[@]}" = 0 ]
