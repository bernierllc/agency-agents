#!/usr/bin/env bash
# The pre-push hook never stages or commits: metadata edits and any failure stop the push for the user to commit,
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
cp "$ROOT/scripts/install-hooks.sh" scripts/
cp -R "$ROOT/.claude/skills/agent-definition-reviewer" .claude/skills/
printf '__pycache__/\n' > .gitignore
printf -- '---\nname: A\ndescription: D\n"tools": Read\n---\nbody\n' > testing/testing-a.md
printf '# notes\n' > notes.md
git add -A
git commit -q -m "add agent"
HOOK="sh scripts/hooks/pre-push"

# 1. An uncommitted or staged edit to a tracked .md stops the push before the scan writes anything.
echo "unrelated edit" >> notes.md
if $HOOK > out.log 2>&1; then echo "hook pushed with an uncommitted .md edit" >&2; exit 1; fi
grep -q 'uncommitted changes' out.log
git diff --quiet -- testing || { echo "hook scanned despite the dirty tree" >&2; exit 1; }
git add notes.md
if $HOOK > out.log 2>&1; then echo "hook pushed with a staged .md edit" >&2; exit 1; fi
grep -q 'uncommitted changes' out.log
git diff --cached --quiet && { echo "hook discarded a staged edit" >&2; exit 1; }
git reset -q; git checkout -q -- notes.md

# 2. A clean tree: the hook writes the metadata (owned fields only) and stops without staging or committing;
#    once the user commits it, the next push goes through and saves the cursor.
echo '{}' > settings.json; git add settings.json  # staged work that is not .md is the user's own and is left alone
if $HOOK > out.log 2>&1; then echo "hook let a push through with metadata to commit" >&2; exit 1; fi
grep -q 'push again' out.log
[ "$(git rev-list --count HEAD)" = 1 ] || { echo "hook made a commit" >&2; exit 1; }
[ "$(git diff --cached --name-only)" = settings.json ] || { echo "hook changed the index" >&2; exit 1; }
[ "$(git diff --name-only)" = testing/testing-a.md ] || { echo "hook touched other files" >&2; exit 1; }
grep -qx '"tools": Read' testing/testing-a.md || { echo "hook rewrote a field it does not own" >&2; exit 1; }
grep -qx 'division: testing' testing/testing-a.md
[ ! -e .metadata-scan-cursor ] || { echo "cursor moved before the edits were committed" >&2; exit 1; }
git reset -q; rm settings.json
git commit -q -am "metadata"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "push after committing the metadata failed" >&2; exit 1; }
[ "$(cat .metadata-scan-cursor)" = "$(git rev-parse HEAD)" ] || { echo "cursor not saved after a clean scan" >&2; exit 1; }

# 2b. Odd file names are scanned; a symlinked .md is never followed, so its target is left alone.
printf -- '---\nname: T\ndescription: D\n---\nbody\n' > target.txt
ln -s ../target.txt testing/testing-link.md
printf -- '---\nname: C\ndescription: D\n---\nbody\n' > 'testing/testing-café.md'
printf -- '---\nname: S\ndescription: D\n---\nbody\n' > 'testing/testing release notes.md'
git add target.txt testing/testing-link.md testing/testing-café.md "testing/testing release notes.md"
git commit -q -m "add odd agents"
target="$(cat target.txt)"
if $HOOK > out.log 2>&1; then echo "hook let a push through with metadata to commit" >&2; exit 1; fi
[ "$(cat target.txt)" = "$target" ] || { echo "scan rewrote a symlink's target" >&2; exit 1; }
git diff --name-only -z | tr '\0' '\n' | sort > names.log
printf 'testing/testing release notes.md\ntesting/testing-café.md\n' | diff - names.log ||
    { echo "scan missed an odd file name or touched a link" >&2; exit 1; }
rm names.log
git commit -q -am "metadata"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "second push failed" >&2; exit 1; }

# 2c. Abandoned metadata edits leave the cursor where it was, so the next push rescans and writes them again.
cursor="$(cat .metadata-scan-cursor)"
printf -- '---\nname: R\ndescription: D\n---\nbody\n' > testing/testing-r.md
git add testing/testing-r.md
git commit -q -m "add agent r"
if $HOOK > out.log 2>&1; then echo "hook let a push through with metadata to commit" >&2; exit 1; fi
git checkout -q -- testing/testing-r.md
[ "$(cat .metadata-scan-cursor)" = "$cursor" ] || { echo "cursor advanced past uncommitted edits" >&2; exit 1; }
if $HOOK > out.log 2>&1; then echo "retry skipped the abandoned edits" >&2; exit 1; fi
[ "$(git diff --name-only)" = testing/testing-r.md ] || { echo "retry did not rescan" >&2; exit 1; }
git commit -q -am "metadata"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "push after committing the metadata failed" >&2; exit 1; }

# 2d. A rewrite keeps the file's mode, leaves an unrelated temp-looking file alone, and leaves no temp file behind.
printf -- '---\nname: X\ndescription: D\n---\nbody\n' > testing/testing-x.md
chmod +x testing/testing-x.md
echo mine > testing/testing-x.md.add-metadata.tmp
git add testing/testing-x.md
git commit -q -m "add agent x"
if $HOOK > out.log 2>&1; then echo "hook let a push through with metadata to commit" >&2; exit 1; fi
[ "$(git diff --name-only)" = testing/testing-x.md ] || { cat out.log >&2; echo "no metadata for x" >&2; exit 1; }
[ -z "$(git diff --summary)" ] || { echo "rewrite changed the file's mode" >&2; exit 1; }
[ "$(cat testing/testing-x.md.add-metadata.tmp)" = mine ] || { echo "rewrite clobbered an untracked file" >&2; exit 1; }
rm testing/testing-x.md.add-metadata.tmp
[ -z "$(find testing -name '.add-metadata.*')" ] || { echo "rewrite left a temp file" >&2; exit 1; }
git commit -q -am "metadata"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "push after committing the metadata failed" >&2; exit 1; }

# 2g. Only commits that change an agent's content count: a metadata commit (whatever its message) credits nobody and
#     bumps no version, and a real edit is credited whatever its message says.
printf -- '---\nname: G\ndescription: D\n---\nbody\n' > testing/testing-g.md
git add testing/testing-g.md
git commit -q -m "add agent g"
if $HOOK > out.log 2>&1; then echo "hook let a push through with metadata to commit" >&2; exit 1; fi
GIT_AUTHOR_NAME=Committer git commit -q -am "tidy"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "a metadata commit counted as an edit" >&2; exit 1; }
grep -qx 'version: 1.0.0' testing/testing-g.md || { echo "a metadata commit bumped the version" >&2; exit 1; }
grep -qi committer testing/testing-g.md && { echo "a metadata commit credited its committer" >&2; exit 1; }
echo more >> testing/testing-g.md
GIT_AUTHOR_NAME=Editor git commit -q -am "chore: update agent metadata (pre-push hook)"
if $HOOK > out.log 2>&1; then echo "hook missed a content edit" >&2; exit 1; fi
grep -qi editor testing/testing-g.md || { echo "an edit was not credited because of its message" >&2; exit 1; }
git commit -q -am "metadata"
$HOOK > out.log 2>&1 || { cat out.log >&2; echo "push after committing the metadata failed" >&2; exit 1; }

# 2f. Pushing a ref other than the checked-out commit is refused (the scan only reads HEAD); deletions and an
#     annotated tag of HEAD are fine.
zero=0000000000000000000000000000000000000000
if $HOOK > out.log 2>&1 <<EOF
refs/heads/other $(git rev-parse HEAD~1) refs/heads/other $zero
EOF
then echo "hook pushed a ref it did not scan" >&2; exit 1; fi
grep -q 'not the checked-out commit' out.log
$HOOK > out.log 2>&1 <<EOF || { cat out.log >&2; echo "hook refused HEAD or a deletion" >&2; exit 1; }
refs/heads/main $(git rev-parse HEAD) refs/heads/main $zero
(delete) $zero refs/heads/gone $(git rev-parse HEAD)
refs/tags/v1 $(git tag -a -m v1 v1 && git rev-parse v1) refs/tags/v1 $zero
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
git checkout -q -- .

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

# 6. install-hooks.sh installs a launcher, so a later change to scripts/hooks/pre-push applies without reinstalling.
git rm -q -r --cached testing/deep > /dev/null; rm -f testing/deep; git commit -q -m "drop deep agent"
sh scripts/install-hooks.sh > out.log
printf '#!/bin/sh\necho launched-current-hook\n' > scripts/hooks/pre-push
"$(git rev-parse --git-path hooks)/pre-push" origin url > out.log 2>&1
grep -q launched-current-hook out.log || { cat out.log >&2; echo "installed hook is a stale copy" >&2; exit 1; }

echo "ok: pre-push hook writes only metadata, never commits, and stops on failures"
