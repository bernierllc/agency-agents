#!/usr/bin/env bash
# The pre-push hook's metadata commit must hold only add-metadata.py's edits, and a failure must stop the push.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FIXTURE="$(mktemp -d "${TMPDIR:-/tmp}/agency-pre-push.XXXXXX")"
trap 'rm -rf "$FIXTURE"' EXIT
cd "$FIXTURE"

git init -q
git config user.name "Test Author"
git config user.email test@example.com
git config commit.gpgsign false
mkdir -p scripts/hooks .claude/skills testing
cp "$ROOT/scripts/add-metadata.py" scripts/
cp "$ROOT/scripts/hooks/pre-push" scripts/hooks/
cp -R "$ROOT/.claude/skills/agent-definition-reviewer" .claude/skills/
printf -- '---\nname: A\ndescription: D\n"tools": Read\n---\nbody\n' > testing/testing-a.md
printf '# notes\n' > notes.md
git add -A
git commit -q -m "add agent"
HOOK="sh scripts/hooks/pre-push"

# 1. An uncommitted edit to a tracked .md stops the push before anything is committed.
echo "unrelated edit" >> notes.md
if $HOOK > out.log 2>&1; then echo "hook pushed with an uncommitted .md edit" >&2; exit 1; fi
grep -q 'uncommitted changes' out.log
[ "$(git rev-list --count HEAD)" = 1 ] || { echo "hook committed despite the dirty tree" >&2; exit 1; }
git checkout -q -- notes.md

# 2. A clean tree: the hook commits the metadata, touching only the agent's owned fields.
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "hook failed on a clean tree" >&2; exit 1; }
[ "$(git rev-list --count HEAD)" = 2 ] || { echo "hook made no metadata commit" >&2; exit 1; }
[ "$(git show --name-only --format= HEAD)" = testing/testing-a.md ] || { echo "metadata commit touched other files" >&2; exit 1; }
grep -qx '"tools": Read' testing/testing-a.md || { echo "hook rewrote a field it does not own" >&2; exit 1; }
grep -qx 'division: testing' testing/testing-a.md

# 3. Frontmatter add-metadata.py will not rewrite stops the push and keeps the cursor.
cursor="$(cat .metadata-scan-cursor)"
printf -- '---\nname: B\ndescription: D\ndivision: a\ndivision: b\n---\nbody\n' > testing/testing-b.md
git add testing/testing-b.md
git commit -q -m "add bad agent"
if $HOOK > out.log 2>&1; then echo "hook pushed past malformed frontmatter" >&2; exit 1; fi
grep -q 'repeated frontmatter key' out.log
[ "$(cat .metadata-scan-cursor)" = "$cursor" ] || { echo "cursor advanced past a failed scan" >&2; exit 1; }

# 4. A cursor that is not a commit falls back to a full scan instead of skipping changes.
git rm -q testing/testing-b.md
git commit -q -m "drop bad agent"
echo 0000000000000000000000000000000000000000 > .metadata-scan-cursor
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "hook failed after a bad cursor" >&2; exit 1; }
grep -q 'running full scan' out.log

echo "ok: pre-push hook commits only metadata and stops on failures"
