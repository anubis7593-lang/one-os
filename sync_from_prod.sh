#!/bin/bash
# Copy prod src/ + fused/ into the instance working tree and commit the difference,
# so instance work always starts from what production actually runs.
set -e
cd /root/inst-v102
git diff --quiet && git diff --cached --quiet || { echo "instance has uncommitted changes; commit first"; exit 1; }
for sub in src fused; do
  (cd /root/one-os && find $sub -type f \( -name '*.py' -o -name '*.js' -o -name '*.html' -o -name '*.css' -o -name '*.json' -o -name '*.md' -o -name '*.txt' \) ! -path '*/__pycache__/*' ! -name '*.bak-*' ! -name 'calls*.jsonl') | while read f; do
    if [ ! -f "$f" ] || ! cmp -s "/root/one-os/$f" "$f"; then mkdir -p "$(dirname $f)"; cp "/root/one-os/$f" "$f"; echo "synced $f"; fi
  done
done
git add -A
git diff --cached --quiet || git commit -qm "Sync from production (self-released changes)

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
echo "sync done: $(git log --oneline -1)"
