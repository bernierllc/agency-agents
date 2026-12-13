---
status: active
---

# Metadata pre-push hook, scan cursor and contributor attribution

Split out of bernierllc/agency-agents#20 (agent-definition-reviewer) at its second design reset. That PR keeps only
what agent review needs from `scripts/add-metadata.py`: rewriting the owned fields (`version`, `author`,
`contributors`, `source`, `division`) in place so a metadata edit never changes an agent's review hash, refusing
frontmatter the reviewer calls malformed, never writing through a symlink, and skipping dot-directories such as the
vendored `.claude/skills`. The hook, the cursor and history attribution are main's behaviour, with these defects.

## Root causes and defects

The hook, the cursor and attribution each guess at state that git already records. The hook guesses which edits are
the scan's from `git diff`, the cursor guesses what was processed from two endpoint trees, and attribution guesses
who edited what from `git log -- <path>`.

1. **The hook's metadata commit is not pushed.** `scripts/hooks/pre-push` commits after git has computed the refs to
   push, so the remote gets the commit before it while the hook prints "Push will include it" (reproduced
   2026-12-13). It also exits 0 when `add-metadata.py` fails, commits with `git add $CHANGED` (word splitting), and
   commits a user's unrelated uncommitted `.md` edits along with the metadata. **Fixed in #20:** the hook no longer
   stages or commits; it fails the push when the scan fails or changes a file, and lists the changed files.
2. **The installer copies the hook.** `scripts/install-hooks.sh` writes to `.git/hooks`, so later hook changes need a
   reinstall. It is wrong in linked worktrees and under `core.hooksPath`, and it can overwrite its own source when
   `core.hooksPath=scripts/hooks`.
3. **Attribution counts every commit that touched the path.** Metadata and review-stamp commits credit their
   committer. Merges are compared against the wrong parent, renames lose history, and a Markdown document converted
   into an agent inherits the document's editors and gets a derived `version` from them. Deleting a file and
   restoring it bumps the major version.
4. **The cursor skips edits that cancel out.** Incremental scans diff `cursor..HEAD`, so an edit followed by a revert,
   or a switch to a divergent branch with the same tree, processes nothing and saves the cursor. A saved cursor is
   not checked to be an ancestor of `HEAD`. (Fixed in #20: the cursor is no longer saved when the scan wrote files,
   and a cursor commit that git has pruned falls back to a full scan.)

## Correct fix

- (Done in #20.) The hook never commits. It runs the scan, and if any file changed it lists them and fails the
  push. The user commits and pushes again. Still to do: it checks the index against `HEAD` and the working tree against the index separately,
  and it scans only when a ref update pushes `HEAD`. The scan selects candidates from the working tree, so a file
  deleted locally (staged or not) is never checked although `HEAD` still has it with stale metadata, and the push
  passes (Codex round 17 on #20 reproduced it; main's hook did the same). Select candidates from `HEAD`'s tree, and
  keep a path pending while its committed metadata needs a rewrite and its working copy is missing.
- Install the hook with `git config core.hooksPath` or a launcher written to `git rev-parse --git-path hooks`, and
  refuse to install when the source and destination are the same file.
- Attribute only commits that change an agent's review hash. Compare each commit with its own parents, follow
  git's rename detection, and start an agent's history at its first agent snapshot. Define what a deletion does to
  history.
- Choose candidate files from the commits in `cursor..HEAD`, not from the endpoint diff. Require the cursor to be an
  ancestor of `HEAD`, and save it only when the commit being recorded contains the scan's metadata.
- Add a fixture test for each defect above. Codex rounds 5 and 6 on #20 have reproductions.

## Affected surfaces

`scripts/add-metadata.py`, `scripts/hooks/pre-push`, `scripts/install-hooks.sh`, `CLAUDE.md` (Metadata Script and
Adding a New Agent), and a new `scripts/test-pre-push-hook.sh` run by `.github/workflows/agent-review.yml`.

## Priority

Medium. Wrong contributor credit and metadata commits left behind locally are visible but cause no data loss. Agent
review is unaffected, because metadata edits never change a review hash.
