#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check one of the owner's signed release tags against the commit it must point at.

    bin/verify-tag.py REPO_URL TAG COMMIT

REPO_URL is an https:// URL, such as https://github.com/archledger/kwin.git. The tag (the fork's
v<X.Y.Z>-pf<N> or Plasma Fusion's v<A.B.C>) must be annotated, point at COMMIT, the tested
commit, and be signed by the owner's release key. The key is the public key committed at
keys/release-signing-key.asc, whose fingerprint must be the release key's. Only the tag is
fetched; nothing from the repository is checked out or run (arch_repo.tags.verify_tag).

Exits 0 when the tag holds, 8 with the reason when it does not or cannot be checked (gpg
missing, a time limit), 2 on a usage error.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = ROOT / "keys" / "release-signing-key.asc"


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    from arch_repo.tags import RELEASE_FPR, primary_fingerprints, verify_tag

    if len(argv) != 3:
        print("usage: verify-tag.py REPO_URL TAG COMMIT", file=sys.stderr)
        return 2
    url, tag, commit = argv
    try:
        fprs = primary_fingerprints(KEY)
    except (OSError, ValueError) as e:
        print(f"verify-tag: {e}", file=sys.stderr)
        return 8
    if fprs != [RELEASE_FPR]:
        held = ", ".join(fprs) or "no key"
        print(f"verify-tag: {KEY.relative_to(ROOT)} holds {held}, not the release key "
              f"{RELEASE_FPR}", file=sys.stderr)
        return 8
    check = verify_tag(url, tag, commit, KEY, RELEASE_FPR)
    print(f"verify-tag: {check.reason}", file=sys.stdout if check.ok else sys.stderr)
    return 0 if check.ok else 8


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
