<!--
SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
SPDX-License-Identifier: CC0-1.0
-->

# plasma-fusion-full-arch

The signed pacman repository of the Plasma Fusion full profile on Arch: `kwin-fusion`, built
from the maintained KWin fork (archledger/kwin), the seven `plasma-fusion` packages built against
it, and the `plasma-fusion-full` metapackage that holds them together. GitHub Actions builds,
signs and publishes them from this repository.

Status: being set up. So far this repository holds its pins, its checks, and the code the
workflows will share (`arch_repo/`): it reads a set's manifest, compares versions as pacman does,
reads a PKGBUILD's package names without running it, and checks the owner's signed tags. The
build, publish and watch workflows come next. Nothing is published yet, and the repository key
does not exist.

## Why a separate repository

ADR 0001 in archledger/plasma-fusion (`docs/adr/0001-two-profile-distribution.md`) splits Plasma
Fusion into two profiles. The stock profile installs next to the distribution's own KWin, on
every current channel. The full profile replaces KWin with the fork, and is a separate choice:
enabling a stock channel must never offer the fork. This repository is the full profile's Arch
channel and nothing else.

- Nothing here pushes to the AUR or to the stock Copr project, and the AUR's PKGBUILD never
  names `kwin-fusion`. A machine receives the fork only from this repository's own section in
  `pacman.conf`.
- The recipes stay in archledger/plasma-fusion (`packaging/arch/`): Plasma Fusion owns what the
  packages are, this repository owns building and publishing them. The signing environment sits
  here, away from plasma-fusion's many workflows.
- The owner's release key never signs here (`keys/never-sign.fpr`). Only this repository's own
  key will.

## Repositories

The live repository, for users:

```ini
[plasma-fusion-full]
Server = https://github.com/archledger/plasma-fusion-full-arch/releases/latest/download
```

Each live publication is a new release, so `releases/latest/download` switches the database, its
signature and the packages at once. There is no `SigLevel` line: Arch's default requires signed
packages, and the installer is to add this repository's key with `pacman-key --add` and
`--lsign-key`.

The candidates, for the test lanes: `[plasma-fusion-full-candidates]` for sets built against
`[extra]` or Arch's testing repositories, and `[plasma-fusion-full-beta]` for sets built against
`kde-unstable` during a Plasma beta. Both use the fixed prerelease `candidates`:

```ini
Server = https://github.com/archledger/plasma-fusion-full-arch/releases/download/candidates
```

A candidates database holds one set at a time, and `current-<database>.json` names it. Every set
also leaves its manifest `set-<R>.json` and its database `set-<R>.db` there.

## Sets

A set is one build of the nine packages. All of them carry the same `pkgrel`, R, which is the
build workflow's run number plus 100, so at least 101; the AUR's stock builds stay at 99 or below.
`plasma-fusion-full` depends on each package at exactly its `pkgver-R`, so a stock build never
satisfies it.

- A candidate is built from commits: the fork's candidate branch, a Plasma Fusion commit and the
  recipes at `recipes.ref` unless the request names another commit. It goes to the candidates
  repository, where the Arch and Fedora lanes test it.
- A candidate reaches live only by promotion, once the lanes have passed and the owner has signed
  the release tags (the fork's `v<X.Y.Z>-pf<N>` and Plasma Fusion's `v<A.B.C>`) on the commits it
  was built from. A promotion publishes the very packages the lanes tested.
- When Arch moves Qt, the live set's own source is rebuilt from those signed tags against the new
  `[extra]` and published without a lane run, always as a complete set. This is the only build
  that goes straight to live.

The build run keeps each set's packages as the artifact `set-<R>` for 90 days; that artifact is
what a promotion publishes.

## Requesting a build

The watch requests the builds it needs itself, among them a candidate for each new
`candidate/<X.Y.Z>-pf<N>` branch of the fork whose fork CI passed. A build can also be requested
by hand, by anyone with `actions: write` on this repository:

```sh
gh workflow run build.yml -R archledger/plasma-fusion-full-arch \
  -f kind=candidate -f target=testing -f signing=repo \
  -f kwin_tag=v<X.Y.Z>-pf<N> -f kwin_commit=<40 hex> -f pf_commit=<40 hex>
```

`target` is `extra`, `testing` or `kde-unstable`. `kwin_tag` names the fork version; for a
candidate the tag need not exist yet. Add `-f pf_tag=v<A.B.C>` or `-f recipes_commit=<40 hex>`
when needed.

## When something fails

Failures become issues in this repository, labelled `arch-repo`, one per condition: a build that
failed, say, or a new Plasma series held until its release passes the lanes. Each body carries a
marker, `<!-- arch-repo:KEY -->`, naming the condition. While the condition lasts its
issue is updated, with one comment per change, rather than opened again, and it is closed when
the condition clears. Each run's job summary says the same, and archledger/plasma-fusion's daily
watcher reports when the watch itself stops running.

## The repository key

Not made yet. It will be a key made only for this repository (ed25519, signing only), held as the
secret `ARCH_REPO_SIGNING_KEY` of the environment `repo-signing`, which only `main` can use. Its
rotation and revocation are written here when it is made.

## Pins

- `recipes.ref`: the archledger/plasma-fusion commit whose `packaging/arch/` recipes builds use
  by default.
- `image.ref`: the Arch container image builds start from, by digest. To move it, pull
  `docker.io/library/archlinux:latest`, write `docker.io/library/archlinux@` followed by
  `podman image inspect --format '{{.Digest}}' docker.io/library/archlinux:latest` into it, and
  open a pull request. An image too old for Arch's current keyring fails the build; this bump is
  the fix.
- `keys/never-sign.fpr`: fingerprints that must never sign here, the owner's release key first.
- `keys/release-signing-key.asc`: the public half of the owner's release key, a copy of
  archledger/plasma-fusion's `.github/release-signing-key.asc`. It never signs here: it only
  verifies the owner's signed tags. `bin/verify-tag.py REPO_URL TAG COMMIT` checks that a tag
  is annotated, points at the tested commit and carries the owner's signature. It reads the key
  into a temporary keyring and refuses a key file whose fingerprint is not
  `F35053398E3C80FE20891B82C10B8492BD7F30C6`, exiting 8 with the reason.

## Checks

`checks.yml` runs `tests` and `lint` on every pull request and every push to `main`, and
`commits.yml` runs `DCO and attribution`, archledger/plasma-fusion's commit rules. The `main`
ruleset requires `tests` and `DCO and attribution`. The tests run in a container:

```sh
podman run --rm -v "$PWD:/r:ro,z" -w /r docker.io/library/archlinux:base sh -c '
  pacman -Syu --noconfirm python python-yaml github-cli git gnupg shellcheck >/dev/null &&
  python -m unittest discover -s tests -v && bash tests/run-shell-tests.sh'
```

Every commit is signed and carries exactly one trailer, its author's `Signed-off-by`
(`git commit -s`).

## Licence

Code is GPL-2.0-or-later, metadata and plain data CC0-1.0. `REUSE.toml` covers the files without
a header, and the licence texts are in `LICENSES/`.
