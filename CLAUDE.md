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
| `author` | GitHub handle of the original creator |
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

## Version Bumping

When modifying an agent, bump its `version` field using semver:

| Change type | Bump | Example |
|-------------|------|---------|
| Fix typos, formatting, minor wording | **patch** | `1.0.0` → `1.0.1` |
| Add new capabilities, sections, or workflows | **minor** | `1.0.0` → `1.1.0` |
| Rewrite personality, change core mission, or rename | **major** | `1.0.0` → `2.0.0` |

**Rule**: If you modify an agent's `.md` file, bump the version. The pre-push hook will handle updating contributor metadata automatically.

## Metadata Script

The `scripts/add-metadata.py` script manages front matter metadata:

```bash
# Incremental scan (default) — only processes files changed since last run
python3 scripts/add-metadata.py

# Full rescan — reprocesses all agent files from scratch
python3 scripts/add-metadata.py --full
```

The script stores its cursor in `.metadata-scan-cursor` (gitignored). On first run or with `--full`, it scans the entire git history. On subsequent runs, it only looks at files changed since the last scan.

This runs automatically as a **pre-push hook** — you don't need to run it manually.

## Adding a New Agent

1. Create `<division>/<division>-<agent-name>.md` in the appropriate directory
2. Add YAML front matter (see schema above) with `version: 1.0.0`
3. Set `author` to your GitHub handle
4. Set `source: bernierllc/agency-agents` for fork-originated agents
5. Write the agent personality, mission, workflows, and deliverables
6. Add the agent to the README roster table in the correct division section
7. Commit and push — the pre-push hook will finalize metadata

## Upstream Sync

This fork tracks `msitarzewski/agency-agents` as the `upstream` remote. Syncs land as squash merges, so `git merge upstream/main` has no useful merge base and local git history can't credit upstream authors. Use `scripts/sync-upstream.py` instead:

```bash
git remote add upstream https://github.com/msitarzewski/agency-agents.git   # once
git fetch upstream main
git checkout -b sync/upstream-YYYY-MM-DD
python3 scripts/sync-upstream.py --dry-run            # see what would change
python3 scripts/sync-upstream.py --summary sync.md    # apply; sync.md is the PR summary
./scripts/test-convert-outputs.sh --update            # refresh the conversion manifest
./scripts/lint-agents.sh
```

What the script does, starting from the last synced upstream commit in `.upstream-sync.json`:

- **New upstream agents** are copied in with full fork front matter: `author` and `contributors` from upstream git history (mapped to GitHub handles via `GITHUB_HANDLES` in `add-metadata.py`), `version` derived from upstream history, `source`, `division`, and the feedback-loop section.
- **Changed upstream files** are three-way merged (base = last synced upstream commit, ours = fork, theirs = upstream), so fork front matter and local edits are kept. Changed agents get a semver bump sized to the upstream change (same rules as above) and any new upstream contributors.
- **Deleted or renamed** upstream files and the generated `scripts/convert-outputs.sha256` are reported, not applied.
- Conflicts are left with markers and listed; the script exits 1 when there are any. A conflicted agent's version bump and new contributors are held in `.upstream-sync.json` under `pending`; after resolving the markers, run `python3 scripts/sync-upstream.py --finalize` (the next sync run also applies them).
- Upstream file modes are kept: a new upstream script stays executable, and a mode change on an existing file is applied.
- Git names with no known GitHub handle are listed; add them to `GITHUB_HANDLES` if you know the handle.
- New agents still need a README roster row if upstream's README change didn't bring one in.

Don't run `add-metadata.py --full` after a sync: it reads this fork's history, where squashed upstream changes look like fork commits.

## Conventions

- Agent files live in division directories, never at the repo root
- File names follow `<division>-<agent-name>.md` pattern
- The README roster must list every agent with a link, specialty, and use case
- Don't modify upstream agents without good reason — prefer adding new fork-only agents
- Security, testing, and documentation agents are our primary fork contributions

## Review Gate

PRs into `main` need the `review:high` label and a passing `Review Gate` check (review-gate 3.1.0, vendored at `scripts/check-review-gate.py`; upstream-owned in bernierllc/claude-skills, never hand-edit). Re-vendor with `python3 .claude/skills/review-gate/scripts/install-workflow.py --force`.
