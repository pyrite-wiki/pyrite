#!/bin/bash
# Shared by the three updaters. A release checkout has no branch to pull.
set -e
cd ~/pyrite

git fetch --tags origin
updater=$1
ref=${2:-${PYRITE_REF:-}}
if [ -z "$ref" ]; then
    tags=$(git tag --list 'v*' --sort=-v:refname)
    ref=$(grep -Em1 '^v[0-9]+\.[0-9]+\.[0-9]+$' <<< "$tags" || true)
    if [ -z "$ref" ]; then
        echo "No release tag (vX.Y.Z) found. Set PYRITE_REF to select a ref." >&2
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

if git merge-base --is-ancestor "$target" HEAD && [ "$target" != "$(git rev-parse HEAD)" ]; then
    echo "The checkout below would move this server back to an older release." >&2
    if git merge-base --is-ancestor HEAD refs/remotes/origin/dev 2>/dev/null; then
        printf 'To keep following dev, run this on every update: PYRITE_REF=dev bash %q\n' "$updater" >&2
    fi
fi
printf 'To switch deliberately after review, run cd ~/pyrite && git checkout --detach --no-overwrite-ignore %s\n' "$target" >&2
exit 1
