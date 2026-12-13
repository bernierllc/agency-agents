#!/usr/bin/env bash
# The pre-push hook's metadata commit must hold only add-metadata.py's edits; it and any failure stop the push,
# and the scan cursor moves only after a scan that changed nothing.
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

# 1b. Anything staged (a non-.md file, or a .md whose working copy matches HEAD) stops the push untouched.
echo '{}' > settings.json
git add settings.json
if $HOOK > out.log 2>&1; then echo "hook pushed with a staged file" >&2; exit 1; fi
grep -q 'staged changes' out.log
git reset -q; rm settings.json
echo "staged edit" >> notes.md
git add notes.md
git show HEAD:notes.md > notes.md
if $HOOK > out.log 2>&1; then echo "hook pushed with a staged .md" >&2; exit 1; fi
grep -q 'staged changes' out.log
git diff --cached --quiet && { echo "hook discarded a staged edit" >&2; exit 1; }
git reset -q

# 2. A clean tree: the hook commits the metadata (owned fields only), then stops so the next push carries it.
if $HOOK > out.log 2>&1; then echo "hook let a push through without its metadata commit" >&2; exit 1; fi
grep -q 'push again' out.log
[ "$(git rev-list --count HEAD)" = 2 ] || { echo "hook made no metadata commit" >&2; exit 1; }
[ "$(git show --name-only --format= HEAD)" = testing/testing-a.md ] || { echo "metadata commit touched other files" >&2; exit 1; }
grep -qx '"tools": Read' testing/testing-a.md || { echo "hook rewrote a field it does not own" >&2; exit 1; }
grep -qx 'division: testing' testing/testing-a.md
[ ! -e .metadata-scan-cursor ] || { echo "cursor moved before the edits were committed" >&2; exit 1; }
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "second push failed" >&2; exit 1; }
[ "$(cat .metadata-scan-cursor)" = "$(git rev-parse HEAD)" ] || { echo "cursor not saved after a clean scan" >&2; exit 1; }

# 2b. Odd file names are scanned; a symlinked .md is never followed, so its target is left alone.
printf -- '---\nname: T\ndescription: D\n---\nbody\n' > target.txt
ln -s ../target.txt testing/testing-link.md
printf -- '---\nname: C\ndescription: D\n---\nbody\n' > 'testing/testing-café.md'
printf -- '---\nname: S\ndescription: D\n---\nbody\n' > 'testing/testing release notes.md'
git add target.txt testing/testing-link.md testing/testing-café.md "testing/testing release notes.md"
git commit -q -m "add odd agents"
target="$(cat target.txt)"
if $HOOK > out.log 2>&1; then echo "hook let a push through without its metadata commit" >&2; exit 1; fi
[ "$(cat target.txt)" = "$target" ] || { echo "scan rewrote a symlink's target" >&2; exit 1; }
git show --name-only --format= -z HEAD | tr '\0' '\n' | sort > names.log
printf 'testing/testing release notes.md\ntesting/testing-café.md\n' | diff - names.log ||
    { echo "metadata commit missed an odd file name or touched a link" >&2; exit 1; }
rm names.log
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "second push failed" >&2; exit 1; }

# 2c. A rejected metadata commit leaves the cursor where it was, so the retry rescans and commits.
cursor="$(cat .metadata-scan-cursor)"
printf -- '---\nname: R\ndescription: D\n---\nbody\n' > testing/testing-r.md
git add testing/testing-r.md
git commit -q -m "add agent r"
printf '#!/bin/sh\nexit 1\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit
if $HOOK > out.log 2>&1; then echo "hook pushed past a rejected commit" >&2; exit 1; fi
grep -q 'metadata commit failed' out.log
[ "$(cat .metadata-scan-cursor)" = "$cursor" ] || { echo "cursor advanced past a rejected commit" >&2; exit 1; }
rm .git/hooks/pre-commit
git reset -q; git checkout -q -- testing/testing-r.md
if $HOOK > out.log 2>&1; then echo "retry skipped the rejected edits" >&2; exit 1; fi
[ "$(git show --name-only --format= HEAD)" = testing/testing-r.md ] || { echo "retry did not rescan" >&2; exit 1; }
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "second push failed" >&2; exit 1; }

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
$HOOK > out.log 2>&1 || grep -q 'push again' out.log || { cat out.log >&2; echo "hook failed after a bad cursor" >&2; exit 1; }
grep -q 'running full scan' out.log

echo "ok: pre-push hook commits only metadata and stops on failures"
