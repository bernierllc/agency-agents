# Agency Agents — Project Guide

## Overview

This is a fork of [msitarzewski/agency-agents](https://github.com/msitarzewski/agency-agents) — a collection of specialized AI agent personalities organized into divisions. We maintain our own agents (security, testing, documentation, etc.) alongside community-contributed upstream agents.

## Repo Structure

```
agency-agents/
├── academic/           # Scholarly rigor agents (anthropologist, historian, etc.)
├── design/             # UI/UX, brand, visual storytelling
├── engineering/        # Frontend, backend, DevOps, security eng, etc.
├── game-development/   # Unity, Unreal, Godot, Roblox, Blender
├── marketing/          # Growth, social, content, China market
├── paid-media/         # PPC, programmatic, paid social
├── product/            # Sprint planning, trends, feedback, feature ideation
├── project-management/ # Orchestration, PM, Jira, production readiness
├── sales/              # Outbound, discovery, pipeline, coaching
├── security/           # Audit, pentest, auth, compliance (fork-only)
├── spatial-computing/  # XR, visionOS, Metal
├── specialized/        # Niche experts (MCP builder, civil eng, etc.)
├── support/            # Ops, finance, legal, docs, incident response
├── testing/            # QA, accessibility, playwright, performance
├── examples/           # Workflow examples (not agents)
├── integrations/       # Tool-specific install guides
├── strategy/           # Playbooks and runbooks
└── scripts/            # Tooling (add-metadata.py, convert.sh, etc.)
```

## Agent Front Matter Schema

Every agent `.md` file must have YAML front matter with these fields:

```yaml
---
name: Agent Display Name
description: One-line description of what this agent does.
version: 1.0.0
author: github-handle
contributors:
  - "contributor-handle-1"
  - "contributor-handle-2"
source: msitarzewski/agency-agents   # or bernierllc/agency-agents
division: engineering                 # matches directory name
color: blue
emoji: 🔧                            # optional
tools: Read, Write, Edit, Bash       # optional
---
```

### Required fields

| Field | Description |
|-------|-------------|
| `name` | Human-readable agent name |
| `description` | What this agent does (single-line scalar, double-quoted if it contains `: `; folded `>` blocks fail lint) |
| `version` | Semantic version (see version bumping below) |
| `author` | GitHub handle of the original creator (quote one YAML would read as another type, such as `author: "123456"`; unquoted, it is kept as written) |
| `source` | Which repo this agent originated from |
| `division` | Directory/division name |
| `color` | Agent color for UI rendering |

### Optional fields

| Field | Description |
|-------|-------------|
| `contributors` | List of GitHub handles who modified the agent |
| `emoji` | Display emoji |
| `tools` | Comma-separated list of tools the agent uses |
| `vibe` | One-line personality summary |
| `reviewed_against` | Guidance version the agent was last reviewed against (`agent-guidance/YYYY-MM-DD`). Written only by the reviewer's `stamp` |
| `reviewed_hash` | Hash of the reviewed content (`sha256:…`). Written only by `stamp`; never hand-edit |

## Agent Review

Agent definitions are reviewed against current Claude, Codex and Gemini guidance by the `agent-definition-reviewer` skill, vendored at `.claude/skills/agent-definition-reviewer` (upstream: bernierllc/claude-skills; refresh with `aec install skill agent-definition-reviewer`). Its `SKILL.md` has the full workflow.

- **When:** any commit that changes an agent's content (body, `name`, `description`, `tools`, other non-bookkeeping fields). Version bumps, contributor updates from `add-metadata.py`, and renames don't count, so a metadata-only commit never needs a review.
- **Enforced by:** the skill's pre-commit hook (install per clone: `aec install skill agent-definition-reviewer`) and the `Agent Review` CI workflow (`check --since origin/main`). Both require a stamp whose hash matches the agent's content; a stamp against older guidance (`outdated`) does not block.
- **How:** ask Claude to review the agent with the agent-definition-reviewer skill. It edits the file, bumps `version` per the table below, and stamps `reviewed_against` / `reviewed_hash`.
- **Bulk:** `python3 .claude/skills/agent-definition-reviewer/scripts/agent_review.py check --all --paths-only` lists every agent needing a review. Agents that are `outdated` (stamped against older guidance) appear there but don't block commits.
- **Guidance cache:** `.claude/skills/agent-definition-reviewer/guidance/cache.md`. Once it's 30 days old, the reviewer refetches the vendor pages before stamping. Commit the refreshed cache and send it upstream.
- **Not agents:** paths in `.agent-review-ignore` are skipped.
- Upstream agents changed by an upstream merge show up in that PR's `Agent Review` check. Review them there, or add them to `.agent-review-ignore` if we decide not to diverge from upstream.

## Version Bumping

When modifying an agent, bump its `version` field using semver:

| Change type | Bump | Example |
|-------------|------|---------|
| Fix typos, formatting, minor wording | **patch** | `1.0.0` → `1.0.1` |
| Add new capabilities, sections, or workflows | **minor** | `1.0.0` → `1.1.0` |
| Rewrite personality, change core mission, or rename | **major** | `1.0.0` → `2.0.0` |

**Rule**: If you modify an agent's `.md` file, bump the version. The pre-push hook updates contributor metadata; when it changes a file it stops the push so you can commit the update.

## Metadata Script

The `scripts/add-metadata.py` script manages front matter metadata:

```bash
# Incremental scan (default) — only processes files changed since last run
python3 scripts/add-metadata.py

# Full rescan — reprocesses all agent files from scratch
python3 scripts/add-metadata.py --full
```

The script stores its cursor in `.metadata-scan-cursor` (gitignored). On first run or with `--full`, it scans the entire git history. On subsequent runs, it only looks at files changed since the last scan.

This runs automatically as a **pre-push hook**. The hook never stages or commits: when the scan updates files (`--fail-on-write`) it lists them and fails the push, so you commit them (with the agent-definition-reviewer pre-commit check) and push again. The cursor advances only when a scan writes nothing and every scanned file's metadata matches the last commit (so a retry before committing still stops the push), and a cursor commit that git has pruned falls back to a full scan. Known defects in the hook, the cursor and contributor attribution (pre-existing, not part of agent review) are planned in `plans/metadata-hook-and-attribution.md`.

It rewrites only the fields it owns (`version`, `author`, `contributors`, `source`, `division`); every other line of the frontmatter is written back exactly as it was, so its edits never change an agent's review hash. `scripts/test-add-metadata-review-hash.py` (run by the `Agent Review` workflow) checks that against every agent. It reads frontmatter with the vendored reviewer's parser (PyYAML, vendored with the skill), so a file the reviewer calls malformed stops the scan (exit 1, cursor not advanced) instead of being rewritten, and so does a rewrite that would change anything besides the owned fields (re-read before writing). Only `.md` files that are regular files in the last commit (`HEAD`, what a push sends) are scanned: a staged-only file waits until it is committed, symlinks and submodules are never followed, a file that is not UTF-8 is not an agent and is skipped, each file's history is read under the exact name it has in `HEAD`, dot-directories such as `.claude/` are skipped at any depth, and so is anything the reviewer excludes (`SKILL.md`, paths in `.agent-review-ignore`). A changed owned field is rewritten as one line (contributors as a two-space block list of quoted names); blank lines and the comment lines after its value (one introducing the next field, say) are kept as written. A `#` anywhere from its key line to the end of its value (a comment, or text YAML might read either way) stops the scan instead, so move that comment to its own line after the value. Flow-mapping frontmatter (`{name: N, ...}`, on one line or several) and an explicit `?` key on any field also stop the scan: write each field as `key: value` on its own line. A plain value YAML reads as another type (`00123`, `1.0`, `null`) is kept as the text written. Whether an agent still reads as one is the agent-definition-reviewer's check (pre-commit hook and `Agent Review` workflow), not this script's.

## Adding a New Agent

1. Create `<division>/<division>-<agent-name>.md` in the appropriate directory
2. Add YAML front matter (see schema above) with `version: 1.0.0`
3. Set `author` to your GitHub handle (quoted if it is all digits)
4. Set `source: bernierllc/agency-agents` for fork-originated agents
5. Write the agent personality, mission, workflows, and deliverables
6. Add the agent to the README roster table in the correct division section
7. Review and stamp it: follow the agent-definition-reviewer skill (`.claude/skills/agent-definition-reviewer/SKILL.md`), then run `python3 .claude/skills/agent-definition-reviewer/scripts/agent_review.py stamp <file>`. The pre-commit hook and CI block an `unreviewed` agent.
8. Commit and push; if the pre-push hook updates metadata it stops the push, so commit its changes and push again

## Upstream Sync

This fork tracks `msitarzewski/agency-agents` as the `upstream` remote:

```bash
git remote add upstream https://github.com/msitarzewski/agency-agents.git
git fetch upstream main
git merge upstream/main
```

After merging, run `python3 scripts/add-metadata.py --full` to ensure all new upstream agents get metadata.

## Conventions

- Agent files live in division directories, never at the repo root
- File names follow `<division>-<agent-name>.md` pattern
- The README roster must list every agent with a link, specialty, and use case
- Don't modify upstream agents without good reason — prefer adding new fork-only agents
- Security, testing, and documentation agents are our primary fork contributions

## Review Gate

PRs into `main` need the `review:high` label and a passing `Review Gate` check (review-gate 3.1.0, vendored at `scripts/check-review-gate.py`; upstream-owned in bernierllc/claude-skills, never hand-edit). Re-vendor with `python3 .claude/skills/review-gate/scripts/install-workflow.py --force`.
