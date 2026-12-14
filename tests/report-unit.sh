#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
export ISSUE=$work/issue GH_LOG=$work/log GITHUB_REPOSITORY=example/arch
mkdir "$work/fake"
export PATH="$work/fake:$PATH"
cat >"$work/fake/gh" <<'FAKE'
#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[0] == "api"
endpoint = args[1]
path = Path(os.environ["ISSUE"])
issue = json.loads(path.read_text()) if path.exists() else {}
method = args[args.index("--method") + 1] if "--method" in args else "GET"
with open(os.environ["GH_LOG"], "a") as log:
    print(method, endpoint, file=log)
if method == "GET" and endpoint.startswith("repos/example/arch/issues?"):
    assert "--paginate" in args and "--slurp" in args
    print(json.dumps([[issue] if issue else []]))
elif method == "GET" and endpoint == "repos/example/arch/labels/arch-repo":
    print('{"name":"arch-repo"}')
elif method == "POST" and endpoint == "repos/example/arch/issues":
    assert not issue
    data = json.load(sys.stdin)
    assert data["labels"] == ["arch-repo"]
    path.write_text(json.dumps(dict(data, number=42, state="open")))
elif method == "PATCH" and endpoint == "repos/example/arch/issues/42":
    issue.update(json.load(sys.stdin))
    path.write_text(json.dumps(issue))
elif method == "POST" and endpoint == "repos/example/arch/issues/42/comments":
    assert json.load(sys.stdin)["body"]
else:
    sys.exit(f"unexpected fake gh arguments: {args!r}")
FAKE
chmod +x "$work/fake/gh"

body=$work/body
key=build-candidate-testing
printf 'First failure\n' >"$body"
bash bin/report.sh open "$key" 'Arch build failed' "$body"
test "$(grep -c '^POST .*/issues$' "$GH_LOG")" = 1
grep -Fq "<!-- arch-repo:$key -->" "$ISSUE"
printf 'Details changed\n' >"$body"
bash bin/report.sh open "$key" 'Arch build failed' "$body"
grep -Fq 'Details changed' "$ISSUE"
test "$(grep -c '^PATCH .*/issues/42$' "$GH_LOG")" = 1
test "$(grep -c '^POST .*/issues/42/comments$' "$GH_LOG")" = 1
echo "  OK creates once and records one comment for a change"

: >"$GH_LOG"
bash bin/report.sh open "$key" 'Arch build failed' "$body"
if grep -Eq '^(PATCH|POST)' "$GH_LOG"; then exit 1; fi
bash bin/report.sh resolve "$key"
grep -Fq '"state": "closed"' "$ISSUE"
test "$(grep -c '^POST .*/issues/42/comments$' "$GH_LOG")" = 1
bash bin/report.sh resolve "$key"
test "$(grep -c '^POST .*/issues/42/comments$' "$GH_LOG")" = 1
echo "  OK unchanged and repeated resolution are silent; resolve comments and closes"

# R72: decide's series key carries a dot (held-series-6.9). It opens, is found again by its marker
# (an unchanged report changes nothing) and resolves.
rm -f "$ISSUE"
: >"$GH_LOG"
key=held-series-6.9
bash bin/report.sh open "$key" 'Plasma 6.9 is held' "$body"
grep -Fq "<!-- arch-repo:$key -->" "$ISSUE"
bash bin/report.sh open "$key" 'Plasma 6.9 is held' "$body"
test "$(grep -c '^POST .*/issues$' "$GH_LOG")" = 1
if grep -q '^PATCH' "$GH_LOG"; then exit 1; fi
bash bin/report.sh resolve "$key"
grep -Fq '"state": "closed"' "$ISSUE"
echo "  OK a key with a dot (held-series-6.9) opens, is found again and resolves"
