---
name: agent-definition-reviewer
description: Use when an agent definition (a Claude Code subagent Markdown file with `name` and `description` frontmatter) is added or changed, when a commit is blocked with `agent-definition-reviewer:`, when asked to review, modernize or audit agent definitions one at a time or in bulk, or when its guidance cache is 30 or more days old. Reviews each definition against cached vendor guidance (Claude, Codex, Gemini), edits it, and stamps `reviewed_against` and `reviewed_hash` in its frontmatter; a pre-commit hook blocks commits of unreviewed or changed definitions.
version: 1.0.0
author: Bernier LLC
---

# Agent definition reviewer

Agent definitions written for older models carry habits that now backfire: shouted `CRITICAL`/`MUST` rules, persona-first descriptions, missing tool limits, instructions to push the model harder. This skill reviews definitions against vendor guidance kept in `guidance/cache.md`, fixes them, and records the review in the file so it is not repeated until the file or the guidance changes.

Two halves, each doing its own job:

- `scripts/agent_review.py` (stdlib Python plus PyYAML, vendored in `scripts/vendor/` so the hook needs no `pip install`) is deterministic: it finds agent definitions, says which need a review, writes the stamp and reports the cache age. The pre-commit hook runs it.
- You do the judgment: refresh the cache when it is stale, review each definition against the rules, and edit it.

Run the script from the repository root as `python3 <this skill>/scripts/agent_review.py …`, where `<this skill>` is the directory holding this file (in a repo where it is installed, `.claude/skills/agent-definition-reviewer`).

## The stamp

A reviewed definition carries two frontmatter lines, written only by `stamp`:

```yaml
reviewed_against: agent-guidance/2026-12-13   # the cache version it was reviewed against
reviewed_hash: sha256:3f9c0a1b2c3d4e5f        # hash of the content that was reviewed
```

The hash covers what the tools that load an agent read: every frontmatter value as YAML reads it, except the bookkeeping fields (`version`, `author`, `contributors`, `source`, `division`, `color`, `emoji`, `vibe`) and the stamp itself, plus the body, with CRLF read as LF and without the blank or whitespace-only lines between the closing `---` and the body. How the frontmatter spells a value does not count: re-quoting `name`, re-spacing, comments, key order (at any depth; list order counts) or line endings (git may convert them between the working tree and a commit) are not changes; editing a value, the tools or the body is. Frontmatter is plain data: anchors, aliases, merge keys (`<<`), tags and line breaks other than LF/CRLF are refused as `malformed` rather than modelled. So writing the stamp, bumping `version` or adding contributors does not mark the file as changed. `stamp` writes its two lines at the mapping's own indentation, re-reads what it would write and refuses unless only the stamp changed (a stamp value on several lines, a flow mapping, a key spelled twice, a YAML document end `...`): fix the frontmatter by hand, then stamp.

`check` reports one status per definition:

| status | meaning | blocks a commit |
|---|---|---|
| `ok` | stamped, unchanged, against the running checker's cache version or a newer one | no |
| `unreviewed` | no stamp | yes, when the commit changes its content |
| `changed` | content differs from what was stamped | yes, when the commit changes its content |
| `outdated` | unchanged, but stamped against a cache version older than the running checker's | no (shows in bulk checks) |
| `malformed` | frontmatter that YAML reads as a mapping with `name` and `description`, but one is empty or not text, or a key is repeated (including one spelled with an escape); it uses an anchor, alias, merge key, tag or a bare carriage return; or a value YAML cannot build (`2026-02-30`); any frontmatter YAML cannot read (keys can be spelled with escapes and an error can stop the parser before them, so it may be an agent: list it in `.agent-review-ignore` if it is not one); a `.md` symlink, a file inside a symlinked directory, or a symlinked directory named on the command line (links are never followed; list it in `.agent-review-ignore` if it is not an agent); or was an agent definition before this change and no longer reads as one (lost a `---` delimiter, `name` or `description`, or is no longer UTF-8) | yes (every mode) |

Frontmatter delimiters are `---` at column zero; a BOM and CRLF line endings are fine, and `stamp` keeps both. `stamp` replaces the stamp lines where they are (or adds them before the closing `---`), so no other line changes field. A comment on a stamp line is not kept: `stamp` owns those two lines. It re-reads the file it would write and refuses to write one that would parse differently.

## Commands

```
agent_review.py check --staged               # what the pre-commit hook runs
agent_review.py check --since origin/main    # the same rule for a branch or PR (CI)
agent_review.py check PATH ...               # files or directories
agent_review.py check --all                  # every tracked or untracked, not ignored .md agent definition
agent_review.py check --all --paths-only     # just the paths needing review, one per line (-z: NUL-separated)
agent_review.py stamp PATH ...               # after you reviewed and edited them
agent_review.py cache                        # cache version and age; exit 1 when stale
agent_review.py cache --checked [--changed]  # record a refresh (see Refresh)
```

A file is an agent definition when it is Markdown whose frontmatter has both `name` and `description` and it is not a `SKILL.md`. Paths matching a glob in `.agent-review-ignore` at the repo root (one per line, repo-relative, `#` comments) are skipped, as are git-ignored files, whether named on the command line or found by a scan, and `stamp` refuses every path `check` skips; a skipped path, or a submodule, is never opened, and its contents are never read from git by the tool (git's own rename detection in `--staged` and `--since` compares blobs, so a repository missing objects fails there with exit 2). A file (or a path in a merge parent) that was not an agent definition on the old side (not a regular file there, not `.md`, a `SKILL.md`, or ignored by that revision's `.agent-review-ignore`) is checked as new. Only `.md` files are agent definitions, whether named or found. A path named on the command line is turned into one repo-relative path as text (`.` applied, and `..` only at its start, so no link is ever crossed), and every rule applies to that path, a git-ignored symlink hiding everything named below it, the file read or written being `<repo root>/<path>`. It must be inside the repository (inside the current directory outside git); an absolute path may reach the root through any name for it, such as a symlink to the repository, and must be spelled as on disk (letter case included); `.gemini` is matched in any letter case. `.agent-review-ignore` must be a regular UTF-8 file spelled exactly so (a different letter case is not it); an invalid one on the old side of `--staged` or `--since` gives no baseline, so the files that diff selects are checked as new; repairing an invalid ignore file selects no definitions by itself, so `--staged` and `--since` leave unchanged files to a direct or bulk `check`. Git paths are always read from the repository root, wherever the script runs. Booleans are YAML 1.2's (`true`/`false`), as Claude Code reads frontmatter, so `name: on` is text. On macOS with `core.precomposeUnicode` (only there: elsewhere the two Unicode forms are different names) names are compared in Unicode NFC: a name can be passed to `check` or `stamp` in either spelling, an `.agent-review-ignore` entry matches either spelling, and a name committed decomposed before precomposition was enabled is still listed, read and checked. A name respelled in the other form is checked as new unless git reports the change as a rename: its old spelling never excuses it, and only makes the check stricter (an agent there that no longer parses as one is malformed). A change to `.agent-review-ignore` that stops excluding a tracked file checks that file as new in `--staged` and `--since`, except in a merge committed with `--staged` where a parent already had it unexcluded with the same content hash (the merge-parent rule below). `--since <rev>` compares `HEAD` with its merge base with `<rev>` only, never with merge parents. `--staged` and `--since` check what changed and take no PATH or `--all`. `--staged` reads the ignore file from the index and `--since` from `HEAD`, so an uncommitted ignore entry hides nothing from the hook or CI; `--since` also reads every file from `HEAD`, not the working tree. Exit codes: 0 nothing to do, 1 review or refresh needed, 2 usage or git error.

## Review workflow

1. **Cache first.** Run `cache`. If it says stale, do Refresh below before anything else; `stamp` refuses while the cache is stale.
2. **Find the work.** A blocked commit lists the files. Otherwise run `check` on the paths you were given, or `check --all --paths-only` for a sweep. Files already `ok` need nothing.
3. **Read `guidance/cache.md`** once: the Formats section for the file's platform and every rule under Rules.
4. **Review each file against every rule.** For each rule that the file breaks, note the line and the fix. Read the whole file; do not stop at the first finding.
5. **Edit the file.** Keep its mission, domain knowledge, checklists and deliverables; change how they are said, scoped and routed. Smallest edit that satisfies the rule. Where a rule calls for a judgment the owner should make (splitting an agent, changing its tools in a way that removes a capability, choosing a model), make no change for it and report it.
6. **Follow the repo's own rules for agent files.** For example, a repo that versions agents (agency-agents: patch for wording, minor for new capability, major for a rewrite) needs the `version` bump in the same edit.
7. **Stamp** the files you reviewed: `stamp PATH ...`. Stamp a file only after reviewing it in this session against the current cache; the stamp is your statement that you did.
8. **Re-run `check`** on the same paths and confirm each is `ok`. In a commit flow, `git add` the files and commit again.
9. **Report** per file: the rules applied, what changed, and anything left for the owner (step 5).

A file with nothing to fix is still stamped after its review, so it is not reviewed again.

### Bulk reviews

For more than about five files, split the list into batches and give each batch to a subagent (one file owned by exactly one subagent; a cheaper model is fine for this). Brief each one with: the paths, the path to `guidance/cache.md`, steps 3 to 6 above, and "do not stamp; return per file the rules applied, the edits made and the owner items". Then check the edits yourself (read the diff), and stamp and re-check from the main session. That keeps the stamp a statement from the agent that verified the work.

## Refresh

Run when `cache` reports stale (`checked` 30 or more days ago), or when asked.

1. Fetch each page in the cache's Sources table. For `claude-latest-model`, open `claude-prompting`'s model table first and use the newest model's page; update the row if it changed.
2. Compare each page with what `guidance/cache.md` says it says: the field lists in Formats, the current model families line, and every rule that cites it. Look for new or removed fields, renamed pages (follow redirects and update the URL), new advice that changes a rule, and advice that no longer appears.
3. Edit `guidance/cache.md` for every difference. Each rule keeps its source citation. Do not add rules from sources outside the table; propose a new source instead.
4. Record the refresh:
   - nothing in the rules or formats changed: `cache --checked` (moves `checked` only, so stamped agents stay `ok`);
   - something changed: `cache --checked --changed` (moves `version` too, so every stamped agent becomes `outdated` and shows in the next bulk check). A second change on the same day writes `YYYY-MM-DD.1`, `.2`, and so on, so agents stamped earlier that day still become `outdated`.
5. If a page cannot be fetched, do not mark the cache checked; say which page failed.
6. The cache lives in this skill directory. If the directory is committed to a repo, commit the refreshed file there. The upstream copy is `agent-definition-reviewer/guidance/cache.md` in the claude-skills repo; send the change there too so the next install starts current. Upstream, that PR also:
   - bumps `version` in this `SKILL.md` (patch for `--checked` only, minor for `--changed`) and the same version in `hooks.json` (`scripts/check-hook-versions.py` fails when they differ);
   - regenerates the manifest with `python3 scripts/generate-manifest.py` (CI runs it with `--check`).

## Installing it in a repo

1. `aec install skill agent-definition-reviewer` in the repo (a project install, so the skill lands in `.claude/skills/agent-definition-reviewer`), and commit that directory: the hook runs the checker and reads the cache from it.
2. aec writes the `git` entry in this skill's `hooks.json` into the repo's active hooks directory as a `pre-commit` block. It runs `check --staged` and fails the commit when a staged agent definition is `unreviewed` or `changed` and the commit changes its content. A repo without the committed checker gets the install message and a blocked commit.
3. Backstop for commits made with `--no-verify` and for clean merges (git commits a merge that needs no conflict resolution without running pre-commit, and its `pre-merge-commit` hook is not told the merged heads), in CI on pull requests (needs full history, e.g. `actions/checkout` with `fetch-depth: 0`):

   ```yaml
   - name: Agent definitions are reviewed
     env:
       BASE_REF: ${{ github.base_ref }}  # through env, so a branch name is never shell-expanded
     run: python3 .claude/skills/agent-definition-reviewer/scripts/agent_review.py check --since "origin/$BASE_REF"
   ```
4. List anything that looks like an agent but is not one (examples, templates) in `.agent-review-ignore`.

Existing definitions start `unreviewed` and block nothing until a commit changes their content. "Content" is the hash above, so commits that only touch bookkeeping fields (a metadata script's rewrite) or only move the file pass. In a merge concluded with `git commit` (after resolving conflicts, or `git merge --no-commit`), an agent definition whose content hash matches its version in a merge parent where it was eligible for review (an agent definition there, not excluded by that parent's `.agent-review-ignore`) passes (it was checked, or not, on that side); a resolution whose content hash differs from every eligible parent's version is checked (one that keeps such a parent's version, such as `git checkout --theirs`, passes as that parent's), and a file that does not parse as an agent definition (`malformed`) blocks whatever its parents held. This rule is `--staged`'s; `--since` (CI) compares with the merge base. A `.md` symlink, or a file reached through a symlinked directory, is never followed: it is `malformed` until `.agent-review-ignore` lists it, so an agent definition is always a regular file the hook reads directly. Files under a `.gemini` directory are skipped with a note and `stamp` refuses them, and a file moved out of one is checked as new: Gemini CLI validates agent frontmatter strictly and would stop loading an agent with a stamp (or with agency-agents' bookkeeping fields). Sweep existing definitions with a bulk review when convenient.

## Limits

- The stamp says a review happened; it does not prove it. CI can check that a stamp is present and matches the content, not that the review was good. A matching stamp against a cache version older than the running checker's is reported `outdated` and passes.
- A stale cache blocks stamping, so 30 days after the last refresh, the first person to edit an agent does the refresh. That is deliberate: reviews are only as current as the guidance.
- Codex TOML agents are not parsed. Apply the rules to them by hand.
- The hook runs the working-tree copy of the checker, so a commit that edits the checker is checked by its own edit. CI runs the committed copy.

<!-- feedback-loop:begin -->
## Feedback

If the `feedback-loop` skill is installed, use it to improve this skill over time:

- When this skill's own instructions cause rework, a wrong default, a missed case or a needless
  pause, log it as it happens: subject `skill:agent-definition-reviewer`, with the phase or section at fault and the
  concrete fix to these instructions.
- At the end of a run, check `skill:agent-definition-reviewer`; if a review is due, make the feedback-loop offer.

If `feedback-loop` is not installed, ignore this section.
<!-- feedback-loop:end -->
