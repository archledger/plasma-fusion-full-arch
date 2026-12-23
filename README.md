<!--
SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
SPDX-License-Identifier: CC0-1.0
-->

# plasma-fusion-full-arch

The signed pacman repository of the Plasma Fusion full profile on Arch: `kwin-fusion`, built
from the maintained KWin fork (archledger/kwin), the seven `plasma-fusion` packages built against
it, and the `plasma-fusion-full` metapackage that holds them together. GitHub Actions builds,
signs and publishes them from this repository.

Status: **live** since Plasma Fusion `v0.10.0` (`live-107`, shipping `kwin-fusion` from
`archledger/kwin` `v6.8.4-pf1` with the seven `plasma-fusion` packages and `plasma-fusion-full`).
To install on Arch Linux, use the [Plasma Fusion installer](https://github.com/archledger/plasma-fusion#install)
with `--full`, and read [`docs/full-profile.md`](https://github.com/archledger/plasma-fusion/blob/main/docs/full-profile.md)
before switching from stock KWin.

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
  key signs repository-key candidates.

## Repositories

The live repository, for users. Its section goes first in `/etc/pacman.conf`, above `[core]` and
`[extra]`:

```ini
[plasma-fusion-full]
Server = https://github.com/archledger/plasma-fusion-full-arch/releases/latest/download
```

pacman takes a package from the first repository that has its name. `bin/resolve.sh` and the
candidate trials resolve the full profile with its repository first, so a machine that lists it
later may not install the packages those checks resolved.

Each live publication is a new release, so `releases/latest/download` switches the database, its
signature and the packages at once. There is no `SigLevel` line: Arch's default requires signed
packages, and the installer adds this repository's key with `pacman-key --add` and
`--lsign-key`.

The candidates, for the test lanes: `[plasma-fusion-full-candidates]` for sets built against
`[extra]` or Arch's testing repositories, and `[plasma-fusion-full-beta]` for sets built against
`kde-unstable` during a Plasma beta. Both use the fixed prerelease `candidates`:

```ini
Server = https://github.com/archledger/plasma-fusion-full-arch/releases/download/candidates
```

A candidates database holds one set at a time, and `current-<database>.json` names it. Every set
also leaves its manifest `set-<R>.json` and its database `set-<R>.db` there.

The publisher refuses sets older than the database's current or archived set manifests.
It uploads packages before the snapshots and database aliases, then removes older packages
only when their uploaded digests match the retained manifests for that database. It removes
the matching package's signature first and leaves replacements and unpaired signatures for
maintainer review. Before pruning a repository-signed set, the publisher verifies its signed
record against the archived manifest, database and remaining package signature digests.
Each signed snapshot, record and record signature must have a unique name in the inventory.
Duplicate control aliases stop publication before the publisher changes any assets.

For a throwaway set the publisher requires a unique trial key and database snapshot. Every
listed manifest for that set must agree on the package, exact target and digest. Before
deleting a matching package it downloads the package, checks the signature embedded in the
archived database with the trial key and compares any remaining detached signature. This
checks consistency, not eligibility for promotion. It keeps packages it cannot verify, the
other database's active set and any trial packages if that database has lost `current`.
The snapshots, records and trial keys stay available.

### Recovering a partial candidates upload

`gh release upload --clobber` deletes a mutable alias before uploading its replacement. The
alias can be missing or the database and its signature temporarily out of sync. Retrying with
the same signed output skips unchanged assets and resumes cleanup. If a hosted job failed after
reaching upload, dispatch a fresh build for a new set number: rerunning the signing job can produce
different signature bytes and collide with immutable assets. The publisher refuses such collisions.
If any repository-signed packages reached the release without both record files, even identical
output cannot resume that set. Never backfill the binding. Dispatch and qualify a higher set.

A failed upload can leave an empty `starter` asset. The publisher never uses or automatically
deletes it. If it occupies an alias the fresh set needs, a maintainer must inspect the failed
asset before recovery. Package assets without a verified archived manifest are left in place.

### Publishing a live set

`bin/publish-live.sh --repo OWNER/NAME --keys-dir DIR (--first | --previous N) OUTDIR` publishes
the output of `sign-set.sh --db plasma-fusion-full` as the release `live-<R>`, titled `Plasma
Fusion full profile, set <R>`, with notes naming the sources, Qt, Plasma and the series bounds.
The caller names the live set its gate verified under `arch-repo-publish`, `--previous N`, or
says with `--first` that it confirmed no live release exists; it must give one of them. Before
it changes anything the publisher checks:

- OUTDIR holds exactly the set's packages and their `.sig` files, `plasma-fusion-full.db`,
  `.db.sig`, `.files`, `.files.sig` and `set.json`. The set is a repository-key set; a candidate
  must also record its approval. Each package has its `set.json` digest, and both databases
  list exactly those files and digests.
- Each signature is one good binary signature by the primary key that `FINGERPRINT` in DIR
  pins, which `plasma-fusion-full-arch.asc` in DIR must be. Expired, revoked, bad or extra
  signatures fail.
- R is greater than every published `live-<N>`, and the newest of them, P, is GitHub's latest
  release. P is N from `--previous N`: when live has moved on since the caller's gate checked
  it, nothing is published (exit 2). Without a live release only `--first` publishes, and only
  when no other release is latest. A `live-<N>` prerelease stops it.
- P's `set.json` describes set P, and P's signed database lists exactly its packages. Each of
  P's packages has that digest and a good signature.

GitHub can accept a new draft before it appears in the release list. After creating it once,
the publisher reads the full list immediately and, if the draft is absent, up to four more
times at 10-second intervals. A failed read, an ambiguous or mismatched draft, or a change
to the published live release IDs stops publication. If the fifth read still lacks the draft,
the publisher exits 2 without uploading anything or changing the latest release.

The release starts as a draft holding the set's files, `plasma-fusion-full-arch.asc`, and P's
packages and signatures. A client that read P's database just before the switch still finds
those packages under `releases/latest/download`. The publisher reads every asset of the draft
back by its ID and compares the bytes, since GitHub's `digest` field may be null. Only then does
it run `gh release edit live-<R> --draft=false --latest`, and GitHub's latest release must then
be that release. GitHub never makes a draft or a prerelease latest, so the `candidates`
prerelease cannot become latest.

It then downloads `releases/latest/download/set.json` with curl, up to 5 times 10 seconds apart,
and compares it with the published `set.json`. A try in which curl cannot start (missing, not
executable, no process) counts as a failed try. Finally it keeps the newest 10 live releases by
set number and deletes older ones with `gh release delete live-<N> --cleanup-tag --yes`. It never
deletes `candidates`, drafts or other names. It also keeps a live release whose tag a draft
shares, because gh looks a tag up among drafts and published releases alike.

The signing key never reaches gh, curl or gpg: before any child starts, the publisher drops
`ARCH_REPO_SIGNING_KEY` and every other variable whose name suggests a credential, except gh's
`GH_TOKEN` and `GITHUB_TOKEN`. curl gets no token at all.

Exit codes (also in `bin/publish-live.sh --help`):

- 0: `live-<R>` is published, latest and served by `releases/latest/download`, and older live
  releases are pruned.
- 2: refused, or stopped before any published release changed. A draft `live-<R>` may remain;
  a rerun with the same output resumes it.
- 5: the draft's names or bytes differ from the expected list. It stays a draft.
- 6: `live-<R>` may be published, but GitHub's latest release or the download was not confirmed
  to be this set, or another step failed before that check passed. Nothing is rolled back or
  pruned.
- 13: published and verified, but a later step, such as pruning, failed. The message starts
  with `published and verified:`.

Which of 2, 6 and 13 an unexpected failure gets depends only on how far publication got: 2
until the publisher runs `gh release edit`, 6 from then (or as soon as a rerun finds `live-<R>`
already published) until the latest and download checks pass, and 13 after them. After the edit,
only a release that, read again, is still a draft exits 2.

Tests shorten the wait with `PUBLISH_LIVE_INTERVAL` (whole seconds); the workflow does not set
it.

### Recovering a live publication

Resuming a partial upload requires the signed OUTDIR of the run that failed. Signing again
gives different signature bytes. The reruns below are for a caller that kept OUTDIR.
Neither CI caller keeps that output. See "Recovering a rebuild's publication" and
"Recovering a promotion's publication" for the CI paths, including an empty draft.

- Exit 2 leaves every published release as it was. An interrupted run can leave the draft
  `live-<R>`. Rerunning with the same signed output resumes it: it keeps the assets that match
  exactly, uploads the rest and publishes. After a failed `gh release edit`, the publisher
  reads the release: a draft exits 2 and resumes the same way. A published release, or one
  whose state cannot be read, goes on to the latest check. If gh cannot even start for that
  read, the publisher exits 6.
- Exit 5 leaves the draft unpublished. A draft with an unexpected, incomplete or different
  asset, another title, another target or the prerelease flag is never reused. Inspect it,
  delete it (`gh release delete live-<R>`; a draft has no tag yet) and rerun. Two drafts that
  could be `live-<R>` stop the publisher until a maintainer removes one.
- Exit 6: `live-<R>` may be published, but GitHub's latest release is another one or could not
  be read, or the download did not return its `set.json` (a slow CDN, say). Nothing is rolled
  back or pruned.
  Check `gh api repos/OWNER/NAME/releases/latest` and the download again. If the release itself
  is wrong, the owner decides on a rollback, for example `gh release edit live-<P> --latest`;
  `live-<P>` still holds P's database and packages.
- Exit 13: published and verified, but listing or deleting old releases failed, or a newer live
  release appeared. If gh deleted a release but not its tag, the tag stays for a maintainer.
  When a newer live release `live-<N>` caused it, a rerun cannot resume `live-<R>`: it exits 2
  with "set R is not newer than live set N". The next publication prunes instead.
- After exit 6 or 13, rerun with the same signed output and the same `--previous N` (or
  `--first` for the first set).
  When `live-<R>` is published, GitHub's latest release, and every asset read back by its ID
  equals the expected list, the publisher repeats the download check and pruning. A published
  `live-<R>` that is not latest, differs in any asset, or has a draft claiming its tag exits 2.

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
  -f kwin_tag=v<X.Y.Z>-pf<N> -f kwin_commit=<40 hex> \
  -f pf_tag=v<A.B.C> -f pf_commit=<40 hex>
```

`target` is `extra`, `testing` or `kde-unstable`. `kwin_tag` names the fork version; for a
candidate the tag need not exist yet. A repository-key candidate also needs the intended
`pf_tag`, `v` followed by the static PKGBUILD version at `pf_commit`. The build uses the commit
even if that tag does not exist yet. To override `recipes.ref`, add `-f recipes_commit=<40 hex>`.
`expect` (`-f expect='qt6-base=6.12.2 qt6-declarative=6.12.2'`) names versions the build root
must have; a mirror behind them fails the build, and the next watch asks again.

A rebuild (`kind=rebuild`) rebuilds the live set's own source after Arch moves Qt. It needs
target `extra`, `signing=repo`, live's two signed tags and three commits, and `live_set`, the
number of the live set it rebuilds. Its `expect` gives `[extra]`'s version of every Qt module
the live set pins. The build job refuses a rebuild without `live_set` and a candidate with one.

```sh
gh workflow run build.yml -R archledger/plasma-fusion-full-arch \
  -f kind=rebuild -f target=extra -f signing=repo -f live_set=<P> \
  -f kwin_tag=<live's> -f kwin_commit=<live's> -f pf_tag=<live's> -f pf_commit=<live's> \
  -f recipes_commit=<live's> -f expect='<each live Qt module>=<its [extra] version>'
```

The run's name is the whole request, one line (wrapped here), and the watch reads it back to find
a build already asked for (`arch_repo/decide.py`):

```text
<kind> <target> <signing> kwin <kwin_tag> <kwin_commit> pf <pf_tag> <pf_commit>
recipes <recipes_commit> live <live_set> expect <expect>
```

An empty tag, `live_set` or `expect` is written `-`, and an empty `recipes_commit` is written
`default`, which the watch reads as `recipes.ref`. A run matches a request only when every input
does. Other tags at the same commits, a blank `pf_tag` or a rebuild of another live set make
another request. So leave an input out rather than type its placeholder: a hand dispatch with
`recipes_commit=default`, `expect=-` or, on a candidate, `live_set=-` gets the blank request's
name, and the watch reads it as that request until `build.yml` refuses it.

The watch does not request a build while a matching run is queued or running. When the newest
attempt of a matching run ended in anything but success, it waits 6 hours from that end and
reports the failure (`build-failed-<hash>`). A candidates database holds one set at a time, so a
candidate run in flight that names both tags holds its database (`[extra]` and testing share
one): the watch requests nothing else there until it ends, and lists what waits in
`deferred-<database>`. A run whose name does not parse, such as one from before these names,
never matches a request, but while in flight it holds the database of the target its second word
names and stops new builds of its kind and target.

## Building a set

`build.yml`'s `build` job builds fork CI's Arch image, archledger/kwin's
`.github/ci/Containerfile.arch` at the requested kwin commit, on `image.ref`'s pinned base. In it,
`bin/build-set.sh` builds the nine packages as the unprivileged user `builder`. The recipes come
from the recipes commit, and Plasma Fusion's PKGBUILD and login check from the Plasma Fusion
commit. `bin/repos.sh` enables the target's Arch repositories in the Arch wiki's order, each with
the `Include` and `Server` lines of the image's `[core]`. makepkg first downloads, verifies and
extracts each source without running a `prepare()` (the recipes have none), and builds only once
the checkout is the requested commit. The job holds no secret and only `contents: read`. The
container gets the script's arguments and nothing of the runner's environment, and sees the
checkout read-only; only `out/` is writable. Before anything is uploaded, the job fails if `out/`
holds anything but regular files and directories that the runner owns: upload-artifact follows
symlinks.

Before it writes the manifest `set.json`, the build checks the set. Each check that fails has its
own exit code in the log:

- 2: the request (a rebuild against `testing`, a short commit, a `pf_tag` that does not name the
  PKGBUILD's version);
- 3: the build root lacks an `expect` version, or moved during the build;
- 4: a part's built-against record has no `records.tsv` row, or the navigation part was not built
  against kwin-fusion;
- 5: a checkout is not the requested commit, makepkg's `?signed` check of a tag failed, or
  `keys/release-signing-key.asc` is not the owner's release key;
- 6: a library the set links resolves to nothing, or comes from a Qt module that its package
  does not pin.

Then `arch-full-pins.sh` reads `set.json` and checks how pacman treats the set's pins. The build
compares the names and SHA-256 digests of `set.json` and the upload packages before and after this
check; it fails if they differ or cannot be hashed. The cases it skipped are listed in the job
summary. The artifacts are `set-<R>` (the nine packages and `set.json`) and `debug-<R>`.

A second job, `attest`, records one build-provenance attestation naming every package. It is
the only job with `id-token: write`, and it checks nothing out and builds nothing: it downloads
`set-<R>` from its own run, checks it again, and attests it. The fork's `Containerfile.arch` is
built in the `build` job, so it never runs where the token is.

## Provenance and signing

The read-only `verify-set` job downloads the artifact by the ID returned by `build`. It verifies
that each package's SHA-256 was attested by the pinned build workflow, in the expected run and
from the expected commit on `main`. Provenance cannot catch a compromised package inside Arch's
own repositories, which would affect Arch's own builds the same way.

`check-set.sh` compares the requested sources and versions with `set.json`, the static Plasma
Fusion PKGBUILD text and each package's `.PKGINFO`. It checks the metapackage's exact package
pins and Plasma holds. It requires `--run-url` from the trusted runner context, `image` from the
workflow checkout's `image.ref`, and an empty `approval` list. The verifier also checks both
owner-signed tags for a rebuild.

For a repository-key candidate, the attestation must match the original upload attempt. Only
`verify-set` and `publish-repo` may retry, with the original artifact ID, archive SHA-256 and
attempt. If any of those are missing, dispatch a new build and qualify the higher set number.
Never replace `set-<R>` or rerun the build to repair a publication.

On success, the publisher downloads the same immutable artifact ID from the same run. The
`repo-signing` environment restricts both publishers to `main`. `sign-set.sh` checks the package
digests again and signs the packages and database files in a temporary keyring. A trial key
can sign only a candidate; its public key is published with the set, and its fingerprint
appears in the signing log and job summary. A rebuild goes on to live, through the checks under
"Signing the live database".

Each repository-key candidate also leaves `artifact-<R>.json` and its detached `.sig` beside
the snapshots. The record binds the repository, set, run, upload attempt, workflow commit and
dispatch inputs to the artifact ID, archive SHA-256 and exact hashes of `set-<R>.json` and
`set-<R>.db`. It also binds the detached package signatures and the other database aliases
(`.db.sig`, `.files`, `.files.sig`) by name and SHA-256 in `signed_files_sha256`, so a retry
cannot replace missing assets with newly signed bytes. The publisher checks the
uploaded packages, signatures, records and snapshots before replacing the database aliases,
then checks those aliases before advancing `current`. It verifies the entire upload before
pruning. A throwaway set cannot be promoted by adding a record later.

## Signing the live database

Only the repository key signs the live database, `plasma-fusion-full`, and only for two kinds of
set: a Qt rebuild of the live set's own signed sources, and a candidate whose promotion has
recorded its approval. A trial key, a throwaway set, a set built against `kde-unstable` and a
candidate without an approval are refused before any key is read.

```sh
bin/sign-set.sh --db plasma-fusion-full --key-env VAR --keys-dir DIR \
  (--live-baseline LIVE | --first) SETDIR OUTDIR
```

OUTDIR then holds exactly what `publish-live.sh` publishes, and no artifact record. LIVE holds
the current live set's `set.json`, `plasma-fusion-full.db` and `.db.sig`, and its anchor
packages: `kwin-fusion`, `plasma-fusion` and `plasma-fusion-full` as its `set.json` names them
(`livegate.baseline_files`). `--first` says that no live set exists; only a promotion may use
it.

**What sign-set.sh verifies itself** (`arch_repo/livegate.py`), from local bytes, before it
imports the key. The key's variable is already out of the environment of every program it starts.

- LIVE holds exactly those files. The database signature is one good signature by the key
  `FINGERPRINT` pins, and `plasma-fusion-full-arch.asc` must be that key. The database lists
  exactly the manifest's files, digests, names and versions.
- `set.json` is not signed, so its sources, tags and set number must agree with the packages the
  database signs (`livegate.anchored_sources`). Each anchor package must have the digest the
  database lists, and its `.PKGINFO` must carry exactly one `xdata` line each of
  `source=<repo>@<commit>` (the fork for `kwin-fusion`, Plasma Fusion for `plasma-fusion`, the
  recipes for `plasma-fusion-full`, as `check-set.sh` defines them), `recipes=<commit>` and
  `set=<N>`. `kwin-fusion`'s version must be the one the fork tag gives, and `plasma-fusion`'s
  the one in the Plasma Fusion tag `v<pkgver>`. A promotion does not call this function on the
  candidate: `check-set.sh` checks the same for all nine of its packages, against the `set.json`
  its signed artifact record binds (each digest, the `.PKGINFO`, the versions from both tags and
  the `xdata` lines).
- Each versioned dependency on a Qt
  module is the exact pin at the manifest's `built_against` version, and each module is pinned
  that way by at least one package. A plain dependency on a Qt module is accepted: no Qt move can
  break it.
- A rebuild: this run's request binds the set (`BUILD_INPUTS`, `SET`, `GITHUB_REPOSITORY` and
  `GITHUB_RUN_ID`). `live_set` is LIVE's set number, and the set number is higher. The three
  sources, both tags, the fork's and Plasma Fusion's `pkgver` and the Plasma series equal live's.
  `expect` names exactly live's Qt modules, the rebuilt packages pin exactly `expect`, and at
  least one pin moved.
- A promotion: a repository-key candidate, not built against `kde-unstable` (a Plasma beta),
  with both tags and a recorded approval. Each status is
  `full-profile/arch` or `full-profile/fedora` on one of the set's commits, and none is listed
  twice. Each Arch status describes `set=<N>`, and one is on the fork commit. N is higher than
  LIVE's set. This is a necessary condition, not the approval check.

**What its caller must have verified**, under `arch-repo-publish`, immediately before: that LIVE
is the current live release, read again from GitHub (for `--first`, that none exists), the
owner's signed tags, and Arch's `[extra]`. A promotion's caller also verifies the signed artifact
binding, provenance and freshly read approval statuses. sign-set.sh has neither GitHub nor root,
so it cannot.

### The rebuild path

`publish-repo` holds `arch-repo-publish` from its first step through `publish-live.sh`, so no
other publication changes live in between. A rebuild has passed `verify-set` (provenance,
`check-set.sh` and both owner tags), and the job downloads the same artifact ID. Then:

1. `bin/check-rebuild.sh`, the step right before signing, has the token and not the key. It
   refuses to start beside `ARCH_REPO_SIGNING_KEY`, and no program it starts, but gh, inherits a
   credential in its environment. It runs as root for the probes and checks:
   - The newest published `live-<P>` is GitHub's latest release, and P is `live_set`.
   - Its `set.json`, signed database and anchor packages, each read by asset ID, pass the checks
     above. No live release, or an unreadable or inconsistent one, refuses.
   - The rebuild's relation to live, as above.
   - Both owner tags on live's commits (`bin/verify-tag.py`).
   - Live resolved against `[extra]` (`bin/resolve.sh`) fails, and only on its own exact Qt pins:
     `classify` says `qt`, and every unsatisfied dependency is a pin the signed database carries.
     A Qt pin of one of Arch's own packages does not count. `[extra]` has every live Qt module
     (`bin/arch-versions.sh`), each unsatisfied pin has moved upstream, and `expect` is exactly
     `[extra]`'s Qt.
   - The complete rebuilt set resolves on `[extra]`.
   - Last, it reads live again, requires the same release and bytes, and writes LIVE.

   A probe error refuses. A record that the rebuild refreshes on the way is allowed, but it is
   never the reason for a rebuild. The probes and the owner-tag fetch run as root in this signing
   job, without the key in their environment. A root process could still read another's
   environment from `/proc`. The job already installs its tools as root from the same Arch
   mirrors, so they add no new trust, and a separate job would release `arch-repo-publish`
   between the check and the signing.
2. `sign-set.sh --live-baseline` verifies LIVE again and signs.
3. `publish-live.sh --previous P` publishes `live-<R>`, P being the set in LIVE, so a live set
   changed by hand since the check is refused before any release changes. The step summary, and
   the failure issue, say what its exit code means. Exit 6 or 13 means live may have changed, so
   neither is reported as a refusal or a failed build.

Neither the dispatch nor `verify-set`'s success decides whether a rebuild reaches live. A live
set that changed after `verify-set` ran is refused here, before the key is read.

### Recovering a rebuild's publication

The signed output exists only inside the `publish-repo` job. A rerun of that job downloads the
set again and signs it again, and the new signatures differ from those already uploaded. So a
rerun can resume nothing; the step summary of `publish-live` says what to do instead.

- Exit 2 changed no published release, but may have left the draft `live-<R>`. Exit 5 leaves the
  draft unpublished because its assets differ. In both cases a maintainer deletes the draft
  (`gh release delete live-<R>`; a draft has no tag yet) and dispatches a fresh rebuild, which
  gets a new set number. Its `live_set` is still the current live set.
- Exit 6: `live-<R>` may be published, but GitHub's latest release or its download was not
  confirmed. Check `gh api repos/OWNER/NAME/releases/latest` and
  `releases/latest/download/set.json`. If `live-<R>` is published, latest and serves its own
  `set.json`, live is fine as it is. If it is wrong, the owner restores the previous set with
  `gh release edit live-<P> --latest`, as in "Recovering a live publication". Do not rerun the
  job: `publish-live.sh` stops at a published `live-<R>` whose signatures differ.
- Exit 13: `live-<R>` is published and verified, and only pruning failed. Nothing needs undoing;
  the next live publication prunes again, or a maintainer deletes the old releases by hand.

### Promoting a candidate

A promotion publishes the very packages the lanes tested, without rebuilding them:

```sh
bin/promote.sh --repo OWNER/NAME --set N --keys-dir DIR --approval AFILE \
  [--first-promote N] [--key-env VAR] [--server-root URL] [--publish-args FILE] OUTDIR
```

It runs as root (the probes run `pacman -Sy`) under `arch-repo-publish`, which its caller holds
through `publish-live.sh`. Every check below runs before the key is touched. The watch's earlier
decision authorizes nothing: everything is read again (`arch_repo/promote.py`).

1. `set-N.json` from `candidates` must describe a repository-key candidate N. A throwaway set
   exits 2.
2. The verified upload (exit 7, or 10 when the artifact is confirmed expired or gone):
   - `artifact-N.json` is signed by the pinned key, with exactly Task 9's fields, types and
     canonical form. It binds this repository, set N, the hashes of `set-N.json` and
     `set-N.db`, and the run in `set.json`'s `run_url`.
   - Its request agrees with `set.json` and names `pf_tag`, never backfilled: `v` followed by the
     static PKGBUILD's version at the Plasma Fusion commit. The recipes commit comes from the
     verified `set.json`, never the current `recipes.ref`.
   - The artifact by its signed ID alone, never by name: not expired, with the same ID, name,
     digest, run, branch, workflow commit and repository. Then the signed run attempt, never the
     latest: `build.yml` on `main`, `workflow_dispatch`, run number + 100 = N.
   - Only `actions/artifacts/<ID>/zip` is downloaded. Its SHA-256 is checked before anything is
     unpacked, and its `set.json` must be `set-N.json` byte for byte.
   - An API error proves no expiry: it exits 7, not 10.
3. Both of the owner's tags, the fork's and Plasma Fusion's, on the commits N was built from
   (`bin/verify-tag.py`; exit 8).
4. `bin/verify-provenance.sh --exact-attempt` for the signed run, attempt and workflow commit.
   Then `bin/check-set.sh` on the unmodified artifact, with `--image-ref` set to the image pin
   at the workflow commit, so a later `image.ref` bump does not matter. Either failing exits 7.
5. Eligibility against a fresh read of live and `[extra]` (Task 11 rule 2):
   - A `kde-unstable` set never reaches live.
   - Live is the newest published `live-<P>`, GitHub's latest, verified against the pinned key.
     Without live, the complete listing must hold no published live release and no release may
     be latest. A listing or `releases/latest` that cannot be read exits 2: it proves nothing.
   - The owner's `--first-promote` is approval evidence (ruling R45, exit 11): it must name N
     when there is no live release, and is refused when there is one.
   - N's own `set-N.db` resolves (not the current candidates alias).
   - Each set's `records.tsv` is read at its own recipes commit. Only a name live alone needs may
     be absent from `[extra]`.
   - Exit 9 when `[extra]` lacks or has moved past a version N links. Plasma's
     `plasma-workspace` must be at least `pins.plasma`, and N's records must not be stale.
   - With live: neither `kwin-fusion` version may go down. An equal version needs live's exact
     fork tag. N must be greater than live's set. And there must be a reason: a fork update,
     other source commits, live unsatisfied in `[extra]`, or stale live records.
6. Approval (exit 11). The required statuses are derived from N's sources and live, never taken
   from AFILE:
   - always `full-profile/arch` with description `set=<N>` on the fork commit (ruling R43; the
     Arch lane posts it on each of a set's three source commits);
   - for each source commit that differs from live's (all three on the first promotion),
     `full-profile/arch` `set=<N>`, plus `full-profile/fedora` for the fork's and Plasma
     Fusion's;
   - `full-profile/fedora` on the fork commit for a fork update, even at the same commit.

   Each `(repo, commit, context)` counts once. The newest status of each must be `success`, less
   than 90 days old and not in the future, its age taken right before the statuses are read.
   The watch's rule 1 (`arch_repo/decide.py`) derives and checks the same list with the same
   functions, `promote.required` and `promote.verified`, the fork commit's Arch status included.

   AFILE, the watch's proposal, is a JSON list of `set.json` approval entries (`repo`, `commit`,
   `context`, `state`, `description`, `target_url`, `created_at`). It must hold exactly those
   statuses, field for field. Only they are written to the published `set.json`'s `approval`;
   the rest of `set.json` is the artifact's.
7. Last, live is read again and must not have changed.

Live's owner tags are not checked again (ruling R44): live's `kwin-fusion` version comes from its
signed package, and its tag text is bound to that package (`livegate.anchored_sources`).

Only then does `promote.sh` run `sign-set.sh --db plasma-fusion-full` with the verified live
baseline, or with `--first` for the first set, into OUTDIR. `publish-live.sh --previous P` (or
`--first`) publishes it.

`--publish-args FILE` (ruling R46) is how Task 11's promote job gets those arguments. FILE must
not exist yet, must lie outside OUTDIR, and its directory must exist and be writable, or
promote.sh exits 2 before any check. On exit 0 only, promote.sh writes exactly one line there:

- `--first` when it signed the first set;
- `--previous P` otherwise, P being the live set it verified and read again under the lock.

The job passes that line to `publish-live.sh`. Nothing is written on any refusal. The line goes
to a temporary file beside FILE, which is then linked into place, so FILE never exists empty or
truncated, and a file that appeared meanwhile is never replaced. If signing succeeds but the
line cannot be written, promote.sh exits 2, leaves no FILE, and OUTDIR must not be published.

The key is the armored private key in VAR, `ARCH_REPO_SIGNING_KEY` by default. Before any
program starts, `promote.sh` takes VAR and `ARCH_REPO_SIGNING_KEY` out of the environment and
never reads the key. Only `sign-set.sh` gets VAR back, once every check has passed. It gets no
token: `GH_TOKEN`, `GITHUB_TOKEN` and every other variable with `TOKEN` in its name stay with the
checks, as `build.yml` keeps the token and the key in separate steps.

Other refusals exit 2: a usage error, a set not eligible, live unreadable, inconsistent or
changed meanwhile, or a probe error. Only exit 0 leaves a signed OUTDIR to publish.

What to do after a refusal:

- After 10, rule 7 rebuilds the set and its lanes run again.
- After 11 for a status 90 days old, rerun that lane; for `--first-promote`, check the owner's
  selection against live.
- After 9, wait for `[extra]`, or relink as a new candidate built against `[extra]`.

### Recovering a promotion's publication

The signed output exists only in the job that ran `promote.sh`. A fresh promotion runs every
check again and signs set N again. The publisher refuses to overwrite different signatures.

- Exit 2 may leave an empty draft after a listing delay. Wait for GitHub's listing to settle.
  Verify that the previous release is still latest (none for the first promotion), there is
  exactly one matching draft with the expected tag, title and target `main`, it is not a
  prerelease, and its asset list is empty. A fresh promotion can reuse that draft.
- For a partial upload or exit 5, inspect the draft and its assets before retrying. A maintainer
  must resolve conflicting drafts or signatures first. Never delete a release based only on a
  missing listing.
- Exit 6: `live-<N>` may be published, but GitHub's latest release or its download was not
  confirmed. Check `gh api repos/OWNER/NAME/releases/latest` and
  `releases/latest/download/set.json`. If `live-<N>` is published, latest and serves its own
  `set.json`, live is fine as it is. If `live-<N>` is still a draft and `live-<P>` is still
  latest (for the first promotion: no release is latest), treat it as exit 2. If it is wrong,
  the owner decides on a rollback, for example `gh release edit live-<P> --latest` (after the
  first promotion there is no earlier live set). Do not promote N again: it signs again, and
  `publish-live.sh` stops at a published `live-<N>` whose signatures differ.
- Exit 13: `live-<N>` is published and verified, and only pruning failed. Nothing needs undoing;
  the next live publication prunes again, or a maintainer deletes the old releases by hand.

In the watch's promote job, publish-live.sh's exit 2 or 5 opens `promote-refused-<N>`. The
watch skips N while it is open. Close it only after resolving the refusal and checking any
draft as above. The watch then considers N afresh. Exits 6 and 13 open `publish-live-<N>`
instead ("The watch").

## Asking Arch

Two probes ask Arch's repositories what a set needs. Publication and the watch use their
answers. Each probe runs pacman in a throwaway root with its own `pacman.conf`, never the
system's configuration, databases or keyring. The configuration enables the target's Arch
repositories in `bin/repos.sh`'s order, served from `--server-root`
(default `https://fastly.mirror.pkgbuild.com`, as `$repo/os/$arch`). `pacman -Sy` needs root, so
the probes run as root in a container. Any failure exits 3 and prints nothing on stdout.

- `bin/resolve.sh --target T --repo NAME=URL [--server-root URL] PKG` puts `[NAME]` at URL
  first, with `SigLevel = Never`: it only resolves, and installs nothing. It runs `pacman -Sy`,
  then `pacman -Sp --print-format '%n %v' -- PKG`.
  - The target's repositories follow `[NAME]`. Users and the candidate trials configure the
    full profile's repository the same way: pacman takes an exact package name from the first
    repository that has it.
  - It prints `ok`, or one `unsatisfied DEP` line per root cause, with DEP exactly as pacman
    writes it.
  - When a package fails on its own dependencies, pacman also reports every dependency on that
    package. Such a line is dropped when pacman's satisfier for it, from
    `pacman -Sddp --print-format '%n' -- DEP`, has failures of its own. A Qt move then reads as
    its Qt pins alone, and a set package missing from the database is still reported.
  - Each DEP must be a dependency string (`arch_repo/versions.py` `parse_dep`) before pacman
    sees it. A name such as `--dbpath=/x` or `core/glibc` exits 3.
  - It confirms dependencies only. pacman 7.1's print mode skips its conflict checks
    (`src/pacman/pacman.c:1292-1298` sets `ALPM_TRANS_FLAG_NOCONFLICTS`; `lib/libalpm/sync.c:509`
    checks conflicts only without it). An empty root has nothing installed to conflict with.
    Any line it does not expect, a conflict included, exits 3.
- `bin/arch-versions.sh --target T [--allow-missing] [--server-root URL] NAME...` prints
  `NAME VERSION` for each name, in the order given. It reads `pacman -Sl` and takes the package
  named exactly NAME in the first repository of the target that has it. Neither provides nor
  groups count. VERSION is upstream: the epoch is kept and the pkgrel dropped, so `1:6.8.4-2`
  becomes `1:6.8.4`.
  - A missing name exits 3. With `--allow-missing` it prints `NAME -` instead.
  - It refuses a name asked for twice and a malformed or duplicate listing.

## The watch

`watch.yml` is scheduled on `main` at minute 17 of every hour.
[GitHub can delay or drop scheduled runs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
When investigating an alert, compare scheduled runs separately from manual dispatches with
`gh run list -R archledger/plasma-fusion-full-arch -w watch.yml -b main --event schedule`.
Check the gaps between run creation times, then queue times, durations and conclusions.
Plasma Fusion's daily monitor counts any successful run on `main` within six hours, including
a manual run. A green monitor result alone cannot confirm hourly scheduling.

The watch's `check` job reads Arch, GitHub and the candidate sets (`arch_repo/gather.py`)
and decides what to do (`arch_repo/decide.py`), with no
environment and no key. The job summary shows the decision as JSON, `[]` when there is nothing to
do. It also lists each set that waits for `[extra]` to have what it links, with the package and
both versions. Then:

- `dispatch` requests each build the decision names, with `gh workflow run build.yml` on `main`.
- `promote` promotes the one approved set the decision names, in `repo-signing` under
  `arch-repo-publish`. `bin/promote.sh` checks everything again and signs ("Promoting a
  candidate"). Only after it exits 0 does `bin/publish-live.sh` publish, with the `--first` or
  `--previous P` that promote.sh wrote. Only the promote.sh step gets `ARCH_REPO_SIGNING_KEY`,
  and promote.sh hands it to `sign-set.sh` alone; `publish-live.sh` gets the token and no key.
  The job summary says what each exit status means.
- `report` opens, updates and closes the watch's issues (`bin/report.sh`).

Once live exists, the watch promotes an approved, eligible set on its own. It never makes the
first live publication on its own: without a live set it promotes nothing until the owner names
the set.

```sh
gh workflow run watch.yml -R archledger/plasma-fusion-full-arch -f promote_set=<N>
```

Its issues, by key (see "When something fails"):

- `approval-expired-<set>`: a status the set's promotion needs is 90 days old; rerun that lane.
- `relink-<set>`: `[extra]` moved past what the set links, so a candidate of its sources is built
  against `[extra]`.
- `relane-<set>`: a fresh candidate of the set's sources is built: its artifact is gone, it is
  approved but fails to resolve or is not above live, or it is a strictly newer fork at live's
  three commits that is no longer approved.
- `binding-<R>`: set R has no valid signed binding, with how to request a still-needed build by
  hand. A set caught while its upload is still under way has none yet: the watch closes the issue
  by itself once R's binding verifies. Record an acknowledgement in `abandoned-sets.json`, which
  also closes it, only for a set whose upload has stopped for good.
- `promote-refused-<set>`: promote.sh refused the set (exit 2, 7, 8, 9, 11 or a status it does not
  document), or publish-live.sh did (2 or 5). The watch skips the set while the issue is open.
  Closing it retries a refusal that may have been transient. The watch closes it once the set can
  no longer be promoted. After promote.sh's exit 10, `relane-<set>` follows instead.
- `publish-live-<set>`: publish-live.sh exited 6 (maybe published, not verified), 13 (published,
  pruning incomplete) or another status. A maintainer closes it.
- `held-series-<a.b>`: live is held at its Plasma series until a release of the next passes the
  lanes.
- `other-move`, `rebuild-tag`, `record-refreshed-by-qt-rebuild` and `record-move-<part>`: live
  needs a rebuild through the lane, its Qt rebuild waits for live's tags, a Qt rebuild refreshed
  records without their lane, or a part's built-against record is stale.
- `deferred-<database>`: requests that wait for one candidates database.
- `build-failed-<hash>`: a build the watch needs failed less than 6 hours ago.
- `build-<kind>-<target>`: `build.yml`'s own failure issue, which the watch closes after a newer
  success of that kind and target.

`abandoned-sets.json`, on `main` and changed only by review, acknowledges a set whose binding will
never be valid. It is a JSON list of

```json
{"repository": "OWNER/NAME", "set": 158, "reason": "...",
 "assets": {"set-158.json": ASSET, "set-158.db": ASSET, "artifact-158.json": ASSET,
            "artifact-158.json.sig": ASSET},
 "replacement": {"set": 160, "binding_sha256": "<64 hex>", "evidence": "..."}}
```

where ASSET is `{"id": ID, "sha256": "<64 hex>"}`, or `null` for an asset confirmed absent. The
replacement is a higher set, and `binding_sha256` is the SHA-256 of its `artifact-<N>.json`, both
verified at review. The watch compares only the four assets with the candidates release. The set
stays excluded either way, and `binding-<R>` is closed only while all four match.

## When something fails

Failures become issues in this repository, labelled `arch-repo`, one per condition: a build that
failed, say, or a new Plasma series held until its release passes the lanes. Each body carries a
marker, `<!-- arch-repo:KEY -->`, naming the condition. While the condition lasts its
issue is updated, with one comment per change, rather than opened again, and it is closed when
the condition clears. Each run's job summary says the same, and archledger/plasma-fusion's daily
watcher reports when the watch itself stops running.

When a rebuild's `publish-live` step fails, the build itself passed, and its issue says how far
live publication got instead: refused (exit 2 or 5), possibly published but not verified (6), or
published and verified with pruning incomplete (13). The watch's promote job reports a
promotion's outcome the same way, under `promote-refused-<set>` or `publish-live-<set>` ("The
watch").

## The repository key

`keys/plasma-fusion-full-arch.asc` is the public signing key. Compare `keys/FINGERPRINT`
with the Arch repository line in `archledger/plasma-fusion`'s `docs/RELEASING.md` and compare
the public key byte for byte with `.github/arch-repo-signing-key.asc` there. The release key
is separate. The repository key is Ed25519, signing only, with no expiry.

**Initial provisioning (owner only).** Use a trusted local checkout without an existing key
or pin and an empty `repo-signing` environment restricted to the protected `main` branch.
Choose a new file in a private local directory (mode 0700), outside Git and shared storage:

```sh
bin/make-repo-key.sh --repo archledger/plasma-fusion-full-arch --revocation-out "$private_file"
```

The generator uses a temporary keyring in `/dev/shm`, saves the revocation certificate
(mode 0600) and both public files, then pipes the private export to the environment secret
`ARCH_REPO_SIGNING_KEY`. It prints only the fingerprint and removes the keyring on exit. Keep
the certificate private and backed up offline. It can revoke the key but cannot recover it.
If the upload fails, check the environment first: GitHub may have accepted the request.
Keep the certificate and public files until the outcome is known. Do not retry blindly.

**Rotation.** Pause dispatches and stop any in-flight signing jobs. With owner approval, retire
the old environment secret and generate a replacement in a clean checkout with the old public
files removed. Preserve the old public key and certificate separately. Update both public keys
and both fingerprint pins together in reviewed changes. Verify a fresh candidate in a clean
guest before resuming distribution. Users must verify the new fingerprint independently and
replace their old trust entry before updating. `publish-live.sh` checks the previous live set's
signatures with the current pin, so it refuses to carry a set the old key signed. The live gates
refuse a live baseline the old key signed too (`Verifier` in `livegate.verify_baseline`), so no
rebuild or promotion runs either. How the first live set after a rotation is published is still
to be decided.

**Revocation.** If the key is lost or compromised, stop signing, remove the environment secret
and warn users to disable the repository. In an isolated keyring import the old public key,
remove the protective colon from the certificate's `-----BEGIN` line and import the certificate
with `gpg --import`. Check that the old fingerprint is marked revoked. Export and distribute
the revoked public key and instructions to remove trust in that fingerprint. Rotate as above
and rebuild affected sets from verified sources. Do not reuse a suspect set or its signatures.

## Pins

- `recipes.ref`: the archledger/plasma-fusion commit whose `packaging/arch/` recipes builds use
  by default. When bumping it, keep `lib/rules.sh` byte-identical to the rules at that commit.
- `image.ref`: the Arch container image builds start from, by digest. To move it, pull
  `docker.io/library/archlinux:latest`, write `docker.io/library/archlinux@` followed by
  `podman image inspect --format '{{.Digest}}' docker.io/library/archlinux:latest` into it, and
  update the matching verification and publisher container pins in `build.yml` and the `check`
  and `promote` container pins in `watch.yml`, and open a pull request. An image too old for
  Arch's current keyring fails the build; this bump is the fix.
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
ruleset requires `tests` and `DCO and attribution`. The tests run in a container. Set `GH_TOKEN`
to a token that can read the public recipe used by the rules-copy test:

```sh
podman run --rm -e GH_TOKEN -v "$PWD:/r:ro,z" -w /r docker.io/library/archlinux:base sh -c '
  pacman -Syu --noconfirm python python-yaml github-cli git gnupg shellcheck >/dev/null &&
  python -m unittest discover -s tests -v && bash tests/run-shell-tests.sh'
```

The probes' tests (`tests/resolve-unit.sh`, `tests/arch-versions-unit.sh`) need no network.
They build small pacman repositories with `repo-add` and serve them from `file://` URLs. They
run the container's real pacman as root, as the container does by default.
`tests/publish-live-unit.sh` runs the live publisher against a fake `gh` that keeps releases in
a directory and a fake `curl`, with disposable keys and the real gpg. `tests/sign-set-unit.sh`
runs the live gate the same way, as root, with a fake `gh`, a fake `bin/verify-tag.py` and tiny
`[extra]` mirrors. A `gpg` and a `python` first on `PATH` record any key import and any process
that saw the key's variable. `tests/promote-unit.sh` runs `promote.sh` the same way, as root:
- a fake `gh` and a fake `bin/verify-tag.py` serve the worlds of `tests/promote_world.py`;
- the key's variable has a name no credential filter matches;
- sentinels for `gh`, `bash`, `python`, `gpg`, `git`, `curl`, `pacman` and the other tools it
  starts record any process that saw the key;
- a shim records each `sign-set.sh` run.

Every commit is signed and carries exactly one trailer, its author's `Signed-off-by`
(`git commit -s`).

## Licence

Code is GPL-2.0-or-later, metadata and plain data CC0-1.0. `REUSE.toml` covers the files without
a header, and the licence texts are in `LICENSES/`.
