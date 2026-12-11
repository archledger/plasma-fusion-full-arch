#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail

python - "$@" <<'PY'
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

out, *options = sys.argv[1:]
out = Path(out)
out.mkdir()
set_number = int(options[0]) if options else 157
signing = options[1] if len(options) > 1 else "repo"
mutation = options[2] if len(options) > 2 else ""
manifest = json.loads(Path("tests/fixtures/set-157.json").read_text())
manifest["set"] = set_number
manifest["signing"] = signing
sources = manifest["sources"]
recipes = sources["recipes"]["commit"]
pins = manifest["pins"]
inputs = dict(kind="candidate", target="testing", signing=signing, expect="",
              kwin_tag=sources["kwin"]["tag"], kwin_commit=sources["kwin"]["commit"],
              pf_tag=sources["plasma_fusion"]["tag"],
              pf_commit=sources["plasma_fusion"]["commit"], recipes_commit=recipes)
(out.parent / "inputs.json").write_text(json.dumps(inputs))

for p in manifest["packages"]:
    p["version"] = p["version"].replace("-157", f"-{set_number}")
    p["file"] = p["file"].replace("-157-", f"-{set_number}-")
exact = [f'{p["name"]}={p["version"]}' for p in manifest["packages"]
         if p["name"] != "plasma-fusion-full"]

def bound(name, op, version):
    e = pins["epoch"].get(name)
    return f"{name}{op}{e + ':' if e else ''}{version}"

with tempfile.TemporaryDirectory() as work:
    info = Path(work) / ".PKGINFO"
    for p in manifest["packages"]:
        name, version, arch = (p[k] for k in ("name", "version", "arch"))
        source = sources["kwin"] if name == "kwin-fusion" else sources["plasma_fusion"]
        if name == "plasma-fusion-full":
            source = sources["recipes"]
        fields = [
            ("pkgname", name), ("pkgbase", name), ("pkgver", version), ("arch", arch),
            ("builddate", "1796968800"), ("packager", "Synthetic Fixture"),
            ("size", "0"), ("pkgdesc", "Synthetic fixture"), ("xdata", "pkgtype=pkg"),
            ("xdata", f'source={source["repo"]}@{source["commit"]}'),
            ("xdata", f"recipes={recipes}"), ("xdata", f"set={set_number}"),
        ]
        if name == "kwin-fusion":
            if mutation == "wrong-fork-version":
                fields[2] = ("pkgver", version.replace("pf1", "pf2"))
            if mutation == "wrong-rel":
                fields[2] = ("pkgver", f"6.8.4.pf1-{set_number - 1}")
            if mutation == "wrong-source":
                fields[-3] = ("xdata", f"source=archledger/kwin@{'b' * 40}")
            if mutation == "wrong-name":
                fields[0] = ("pkgname", "kwin")
            if mutation == "unknown-field":
                fields.append(("other", "unexpected data"))
        if name == "plasma-fusion-full":
            if mutation == "wrong-recipes":
                fields[-2] = ("xdata", f"recipes={'b' * 40}")
            fields += [("depend", value) for value in exact
                       if mutation != "missing-exact" or not value.startswith("kwin-fusion=")]
            for member in pins["plasma_held_depends"]:
                fields += [("depend", bound(member, ">=", "6.8.0")),
                           ("depend", bound(member, "<", "6.8.80"))]
            for member in pins["plasma_held_conflicts"]:
                if mutation == "missing-conflict" and member == "plasma-nm":
                    continue
                word = bound(member, ">=", "6.8.80")
                if mutation == "missing-epoch" and member == "bluedevil":
                    word = "bluedevil>=6.8.80"
                fields.append(("conflict", word))
        info.write_text("".join(f"{key} = {value}\n" for key, value in fields))
        path = out / p["file"]
        subprocess.run(["bsdtar", "-cf", str(path.resolve()), "--zstd",
                        "-C", work, ".PKGINFO"], check=True)
        p["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
(out / "set.json").write_text(json.dumps(manifest) + "\n")
PY
