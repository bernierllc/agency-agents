#!/usr/bin/env bash
# The pre-push hook's metadata commit must hold only add-metadata.py's edits; it and any failure stop the push,
# and the scan cursor moves only after a scan that changed nothing.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FIXTURE="$(mktemp -d "${TMPDIR:-/tmp}/agency-pre-push.XXXXXX")"
trap 'rm -rf "$FIXTURE"' EXIT
cd "$FIXTURE"
exec < /dev/null  # the hook reads ref updates on stdin; each case below says what is pushed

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

# 2d. A rewrite keeps the file's mode, leaves an unrelated temp-looking file alone, and leaves no temp file behind.
printf -- '---\nname: X\ndescription: D\n---\nbody\n' > testing/testing-x.md
chmod +x testing/testing-x.md
echo mine > testing/testing-x.md.add-metadata.tmp
git add testing/testing-x.md
git commit -q -m "add agent x"
if $HOOK > out.log 2>&1; then echo "hook let a push through without its metadata commit" >&2; exit 1; fi
[ "$(git show --name-only --format= HEAD)" = testing/testing-x.md ] || { cat out.log >&2; echo "no metadata commit for x" >&2; exit 1; }
git ls-files -s testing/testing-x.md | grep -q '^100755 ' || { echo "rewrite dropped the executable mode" >&2; exit 1; }
[ "$(cat testing/testing-x.md.add-metadata.tmp)" = mine ] || { echo "rewrite clobbered an untracked file" >&2; exit 1; }
rm testing/testing-x.md.add-metadata.tmp
[ -z "$(find testing -name '.add-metadata.*')" ] || { echo "rewrite left a temp file" >&2; exit 1; }
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "second push failed" >&2; exit 1; }

# 2e. An agent that stops reading as one (its closing --- deleted) stops the push and keeps the cursor.
cursor="$(cat .metadata-scan-cursor)"
printf -- '---\nname: X\ndescription: D\nbody\n' > testing/testing-x.md
git commit -q -am "break agent x"
if $HOOK > out.log 2>&1; then echo "hook pushed past an agent that no longer reads as one" >&2; exit 1; fi
grep -q 'no longer reads as one' out.log
[ "$(cat .metadata-scan-cursor)" = "$cursor" ] || { echo "cursor advanced past a broken agent" >&2; exit 1; }
git rm -q testing/testing-x.md
git commit -q -m "drop agent x"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "push after dropping x failed" >&2; exit 1; }

# 2f. Pushing a ref other than the checked-out commit is refused (the scan only reads HEAD); deletions are fine.
zero=0000000000000000000000000000000000000000
if $HOOK > out.log 2>&1 <<EOF
refs/heads/other $(git rev-parse HEAD~1) refs/heads/other $zero
EOF
then echo "hook pushed a ref it did not scan" >&2; exit 1; fi
grep -q 'not the checked-out commit' out.log
$HOOK > out.log 2>&1 <<EOF || { cat out.log >&2; echo "hook refused HEAD or a deletion" >&2; exit 1; }
refs/heads/main $(git rev-parse HEAD) refs/heads/main $zero
(delete) $zero refs/heads/gone $(git rev-parse HEAD)
EOF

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

# 5. A directory replaced by a link to outside the tracked path is never followed, even by --full.
git rm -q --cached -r . > /dev/null
rm -rf testing outside .metadata-scan-cursor
mkdir -p testing/deep outside
printf -- '---\nname: D\ndescription: D\n---\nbody\n' > testing/deep/testing-d.md
git add testing/deep/testing-d.md scripts .claude
git commit -q -m "add deep agent"
rm -rf testing/deep
printf -- '---\nname: O\ndescription: D\n---\nbody\n' > outside/testing-d.md
ln -s ../outside testing/deep
python3 scripts/add-metadata.py --full > out.log 2>&1 || { cat out.log >&2; echo "full scan failed" >&2; exit 1; }
[ "$(cat outside/testing-d.md)" = "$(printf -- '---\nname: O\ndescription: D\n---\nbody')" ] ||
    { echo "full scan wrote through a directory link" >&2; exit 1; }

echo "ok: pre-push hook commits only metadata and stops on failures"
