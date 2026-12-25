---
name: home-dir-arc-fuse-mounts
description: "Difficulty — recursive searches above network-backed FUSE mounts can stall. Check live mounts and search the relevant project subdirectory."
review_sources: [scripts/hook-multi-mount-search-guard.py]
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-recursive-search-rooted-above-network-backed-fuse-mounts-traverses-all-of-them]
grounding_judged: d4fa981d77c75ec9d1849cacc12bad5b4c82c11b951353ce0a69ce181711ba92
created: 2026-06-23
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Searching above network mounts

## Difficulty

A broad recursive search can reach an entire network-backed filesystem and stall while reading metadata. Verify the mount type, search root and actual namespace. Location and latency vary by installation.

## Principle

To avoid pathologically slow searches that hammer network-backed FUSE mounts, scope every recursive find, grep -r, rg, fd, Grep or Glob to the specific repository or subdirectory needed, pinning its absolute path, and never root it at the home directory, ~, $HOME or any ancestor of two or more such mounts.

## Goal class

bounded-cost recursive file search

## Grounded in

- [[a-recursive-search-rooted-above-network-backed-fuse-mounts-traverses-all-of-them]]

## Guidance

In June 2026 this installation had five direct home-directory mounts. The mount table changes as worktrees start and stop. Check the effective mount namespace and resolved search root, including nested mounts, before applying this observation.

FUSE alone does not establish that a filesystem is remote. Some network-backed mounts fetch files lazily, so an unbounded scan can consume local storage as well as time.

Use a known subdirectory of the intended project. The Core guard covers recursive searches at or above a FUSE mount and allows searches strictly inside it. Give any authorized delegate the same bounded search root.

When installed, `scripts/hook-multi-mount-search-guard.py` checks the live mount table for covered recursive commands. Inspect the active client wiring and use a precise search directory even if the guard is absent.

> verified by: a `mount` listing filtered to that VCS tool's FUSE type on 2026-06-23 (5 mounts under /home/the0); the guard hook lives in the instructions repo.

## See also

- [[delegatable-work-patterns]] covers scope and evidence for a delegated search.
