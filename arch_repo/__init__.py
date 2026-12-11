# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The full profile's Arch repository: sets, versions, recipes and tags, read without running them.

- versions: pacman's version order (vercmp), dependency strings, and the class of an Arch move.
- manifest: a set's set.json (schema 1), what it links, its records, and the database names.
- pkgbuild: a PKGBUILD's package names and version, read as text.
- tags: the owner's signed tag on the tested commit.
"""
