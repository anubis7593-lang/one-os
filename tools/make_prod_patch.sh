#!/bin/bash
# Build the exact patch that turns PRODUCTION (/root/one-os, no git) into this repo's HEAD.
# Covers src/ and fused/: files in HEAD, plus files ever tracked in history that still exist
# in production (so deletions are included). Output: the patch path on stdout.
#   usage: tools/make_prod_patch.sh [output.patch]
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
PROD=${ONE_PROD_ROOT:-/root/one-os}
OUT=${1:-/tmp/oneos-prod-$(date +%Y%m%d-%H%M%S).patch}
WORK=$(mktemp -d /tmp/oneos-prodpatch-XXXX)
trap 'rm -rf "$WORK"' EXIT
cd "$REPO"
git ls-tree -r --name-only HEAD -- src fused > "$WORK/head.txt"
git log --all --name-only --pretty=format: -- src fused | sort -u | grep -v '^$' > "$WORK/ever.txt"
sort -u "$WORK/head.txt" "$WORK/ever.txt" > "$WORK/all.txt"
mkdir "$WORK/t" && cd "$WORK/t" && git init -q
while read -r f; do [ -f "$PROD/$f" ] && { mkdir -p "$(dirname "$f")"; cp "$PROD/$f" "$f"; }; done < "$WORK/all.txt"
git add -A && git -c user.name=x -c user.email=x@x commit -qm prod --allow-empty
git rm -rq --ignore-unmatch . >/dev/null
while read -r f; do mkdir -p "$(dirname "$f")"; git -C "$REPO" show "HEAD:$f" > "$f"; done < "$WORK/head.txt"
git add -A
git diff --cached HEAD > "$OUT"
git diff --cached --stat HEAD | tail -1 >&2
echo "$OUT"
