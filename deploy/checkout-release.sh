#!/bin/bash
# Shared by the three updaters. A release checkout has no branch to pull.
set -e
cd ~/pyrite

git fetch --tags origin
ref=${1:-${PYRITE_REF:-}}
if [ -z "$ref" ]; then
    tags=$(git tag --list 'v*' --sort=-v:refname)
    ref=${tags%%$'\n'*}
    if [ -z "$ref" ]; then
        echo "No release tag (v*) found. Set PYRITE_REF to select a ref." >&2
        exit 1
    fi
fi

# A named branch should use its fetched tip, not a stale local branch.
if ! target=$(git rev-parse -q --verify "refs/tags/$ref^{commit}" ||
              git rev-parse -q --verify "refs/remotes/origin/$ref^{commit}" ||
              git rev-parse -q --verify --end-of-options "$ref^{commit}"); then
    echo "Unknown Pyrite ref $ref" >&2
    exit 1
fi
current=$(git symbolic-ref -q --short HEAD || git describe --tags --always)
changes=$(git status --porcelain --untracked-files=normal)
if [ -n "$changes" ]; then
    printf 'Refusing to update %s with local changes. Save them first.\n' "$current" >&2
elif ! git merge-base --is-ancestor HEAD "$target"; then
    printf 'Refusing to update %s. HEAD is not an ancestor of %s.\n' "$current" "$ref" >&2
else
    git checkout --detach --no-overwrite-ignore "$target"
    printf 'Deploying Pyrite %s (%s)\n' "$ref" "$(git rev-parse --short HEAD)"
    exit 0
fi

printf 'To switch deliberately after review, run cd ~/pyrite && git checkout --detach --no-overwrite-ignore %s\n' "$target" >&2
exit 1
