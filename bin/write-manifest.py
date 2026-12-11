#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Write a built set's manifest, PKGDIR/set.json (schema 1, arch_repo/manifest.py).

    bin/write-manifest.py --kind K --target T --signing S --set R --sources FILE --pins FILE
                          --records FILE --linked FILE --image REF --run-url URL PKGDIR

Each FILE is JSON:
  --sources  the manifest's sources: kwin, plasma_fusion and recipes, each {repo, commit, tag}
  --pins     pins.sh's output, {"pins": {...}, "built_against": {...}}: its pins become the
             manifest's pins, and built_against the manifest's own top-level field
  --records  {part: {key: value}}: each part's built-against record from the built packages
  --linked   {Arch package: upstream version}: the owner of every library the set links

built_from follows --kind (a candidate is built from commits, a rebuild from tags), built_at is
now in UTC, and approval is empty. Each non-debug PKGDIR/*-R-<arch>.pkg.tar.zst is hashed;
debug packages, signatures and other sets' packages are left out. The manifest is checked as
arch_repo.manifest.load reads it before it is written. Exits 2, naming the field, when an input
or the set is refused; nothing is written then.
"""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# NAME-PKGVER-PKGREL-ARCH.pkg.tar.zst; pkgver, pkgrel and arch hold no hyphen.
PACKAGE_FILE = re.compile(r"(.+)-([^-]+)-([^-]+)-([^-]+)\.pkg\.tar\.zst")
BUILT_FROM = {"candidate": "commit", "rebuild": "tag"}


def read_json(path: str, flag: str):
    """A JSON input, refusing a repeated key as load() does."""
    from arch_repo.manifest import ManifestError, no_repeated_keys

    try:
        return json.loads(Path(path).read_text(), object_pairs_hook=no_repeated_keys)
    except ManifestError as e:
        raise ManifestError(f"{flag}: {e}") from None
    except (OSError, ValueError) as e:
        raise ManifestError(f"{flag}: cannot read {path} as JSON ({e})") from None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    from arch_repo.manifest import ManifestError, dump, load

    p = argparse.ArgumentParser(prog="write-manifest.py", description=__doc__.split("\n")[0])
    p.add_argument("--kind", required=True, choices=sorted(BUILT_FROM))
    for flag in ("--target", "--signing", "--sources", "--pins", "--records", "--linked",
                 "--image", "--run-url"):
        p.add_argument(flag, required=True)
    p.add_argument("--set", required=True, type=int)
    p.add_argument("pkgdir", type=Path)
    args = p.parse_args(argv)

    try:
        pins = read_json(args.pins, "--pins")
        if not isinstance(pins, dict) or set(pins) != {"pins", "built_against"}:
            raise ManifestError('--pins: not pins.sh\'s output, {"pins": …, "built_against": …}')
        packages = []
        for path in sorted(args.pkgdir.glob("*.pkg.tar.zst")):
            m = PACKAGE_FILE.fullmatch(path.name)
            if not m or m[3] != str(args.set) or m[1].endswith("-debug"):
                continue
            packages.append({"name": m[1], "version": f"{m[2]}-{m[3]}", "arch": m[4],
                             "file": path.name, "sha256": sha256(path)})
        manifest = {
            "schema": 1, "set": args.set, "kind": args.kind, "target": args.target,
            "built_from": BUILT_FROM[args.kind], "signing": args.signing,
            "sources": read_json(args.sources, "--sources"),
            "pins": pins["pins"], "built_against": pins["built_against"],
            "records": read_json(args.records, "--records"),
            "linked": read_json(args.linked, "--linked"),
            "image": args.image, "packages": packages, "run_url": args.run_url,
            "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "approval": [],
        }
        text = dump(load(json.dumps(manifest)))
    except ManifestError as e:
        print(f"write-manifest: {e}", file=sys.stderr)
        return 2
    out = args.pkgdir / "set.json"
    partial = args.pkgdir / ".set.json.partial"
    partial.write_text(text)
    partial.replace(out)
    print(f"write-manifest: {out}: set {args.set}, {len(packages)} packages")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
