#!/usr/bin/env bash
# pre-commit: refuse held-back (test_private) or non-redistributable data, by path and by content.
set -u
files=$(git diff --cached --name-only --diff-filter=ACMR)
bad=$(echo "$files" | grep -E "test_private|pool/private|pool/restricted|benchmark/private|processed/private|processed/restricted")
if [ -n "$bad" ]; then
  echo "Refusing to commit private/restricted data:"; echo "$bad"; exit 1
fi
for x in $(echo "$files" | grep -E "\.jsonl$"); do
  if git show ":$x" | grep -qE '"split": ?"test_private"'; then
    echo "Refusing to commit: $x contains a test_private item"; exit 1
  fi
done
exit 0
