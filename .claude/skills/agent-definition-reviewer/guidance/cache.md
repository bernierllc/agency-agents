---
version: 2026-12-13
checked: 2026-12-13
---

# Agent definition guidance (cache)

`version` is the date this guidance last changed in substance; reviewed agents are stamped with it (`reviewed_against: agent-guidance/<version>`). `checked` is the date the sources below were last compared against this file. When `checked` is 30 or more days old, refresh it (SKILL.md, Refresh) before reviewing. Change `version` only when a rule below changed, so a refresh that finds nothing new does not make every agent `outdated`.

## Sources

Each rule below cites one of these by its short id, or says `local guidance` where it is this skill's own judgment and no vendor page states it. Refresh re-reads every source.

| id | page | what it is for |
|---|---|---|
| claude-subagents | https://code.claude.com/docs/en/sub-agents | Claude Code agent file format, frontmatter fields, delegation, best practices |
| claude-prompting | https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices | System-prompt writing for current Claude models; links one page per model |
| claude-latest-model | https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2 | Newest-model page: what to remove from prompts written for earlier models. On refresh, follow claude-prompting's model table to the newest page and update this row |
| codex-subagents | https://learn.chatgpt.com/docs/agent-configuration/subagents | Codex custom agents (TOML), fields, sandbox inheritance, best practices. Was developers.openai.com/codex/subagents, which redirects here |
| gemini-subagents | https://geminicli.com/docs/core/subagents/ | Gemini CLI agent file format, fields, delegation |

Current model families when this was checked: Claude 5 (Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5); Codex `gpt-6-luna`, Sol, Astra; Gemini 3.

## Formats

- **Claude Code** (claude-subagents): Markdown, YAML frontmatter, body is the whole system prompt. Only `name` and `description` are required. Known fields: `name`, `description`, `tools`, `disallowedTools`, `model` (`sonnet`, `opus`, `haiku`, `fable`, a full id, or `inherit`; default is the parent's model), `permissionMode`, `maxTurns`, `skills`, `mcpServers`, `hooks`, `memory`, `background`, `omitClaudeMd`, `effort`, `isolation`, `color`, `initialPrompt`, `autoCompactWindow`, `experimental.cacheTtl`. Multi-word fields are camelCase. An unknown field is ignored with no error, so a misspelled real field silently does nothing. The opening `---` must be line 1 or the file does not load. `claude plugin validate <dir>` checks files.
- **Gemini CLI** (gemini-subagents): Markdown, YAML frontmatter, body is the system prompt. `name` (lowercase letters, digits, `-`, `_`) and `description` required; optional `kind`, `tools`, `mcpServers`, `model` (default `inherit`), `temperature`, `max_turns` (default 30), `timeout_mins` (default 10). Subagents cannot call other subagents.
- **Codex** (codex-subagents): TOML files in `.codex/agents/` with `name`, `description`, `developer_instructions`; optional `model`, `model_reasoning_effort`, `nickname_candidates`. `sandbox_mode`, `approval_policy`, `model_provider` and `mcp_servers` in an agent file do nothing: subagents inherit the parent's sandbox. This skill reviews Markdown definitions; a Codex TOML file gets the same rules applied by hand.

## Rules

Each rule says what to look for and what to do. Apply the ones that fit the file's platform.

### Routing: the description

1. **The description says when to use the agent, not who it is.** It is what the main agent reads to decide whether to delegate (claude-subagents, gemini-subagents, codex-subagents). Lead with the job and the situations that call for it; Gemini adds example scenarios. Drop personality and credentials ("world-class", "expert with 15 years") from it.
2. **Keep it short and move detail into the body.** Every description is loaded into the parent's context on every turn; the body loads only when the agent runs. Claude Code warns when all descriptions together pass 15,000 tokens (claude-subagents). Aim for one to three sentences.
3. **Make it specific enough to single this agent out** from its neighbours in the same collection (claude-subagents best practices). Two agents whose descriptions both claim "code review" will be picked at random.
4. **"Use proactively" only where proactive delegation is wanted** (claude-subagents). Current models delegate readily, so do not add it by default (claude-latest-model, Set expectations for subagents).

### Scope and tools

5. **One focused job per agent** ("narrow and opinionated", codex-subagents; "design focused subagents", claude-subagents). A body that covers several unrelated jobs is a split candidate; report it rather than splitting silently.
6. **List `tools` explicitly with only what the job needs.** Leaving `tools` out gives the agent every tool the parent has (claude-subagents, gemini-subagents). A reviewer or auditor that only reads needs no `Edit`/`Write`; note that `Bash` can still change files. Leave `Agent` out unless the agent must start its own subagents.
7. **State limits in the body as plain instructions** ("Do not edit files", "report, do not fix"), and do not treat them as enforcement: instructions do not create a sandbox (codex-subagents). Real limits come from `tools`, `disallowedTools`, hooks or the parent's permissions.
8. **Leave `model` unset (inherit) unless there is a reason**, and say the reason in the review: a cheap model for a narrow, high-volume job is a good one (claude-subagents, codex-subagents). Remove hard-coded model names from older generations (for example `gpt-4`, `claude-3*`, `sonnet-3*`, `o1`, `gemini-1.5`), both in frontmatter and in the body.

### The body (system prompt)

9. **Write the body for an agent that starts with nothing.** A subagent does not see the conversation, the parent's system prompt or (with `omitClaudeMd`) CLAUDE.md; it gets only its body and the delegation message (claude-subagents). The body says what the agent does when invoked, in what order when order matters, and what it must hand back to the parent: the shape of its final report or summary (codex-subagents: summaries, not raw output).
10. **Drop aggressive emphasis.** `CRITICAL`, `MUST`, `NEVER`, `ALWAYS`, `IMPORTANT`, all-caps sentences and alarm emoji (`🚨`) headings were written to get older models to comply. Current Claude models follow the system prompt closely and over-trigger on them; write "Use X when…" instead of "CRITICAL: You MUST use X…" (claude-prompting, Tool usage). Rename `🚨 Critical Rules` sections to plain headings such as `Rules` or `Boundaries`.
11. **Give the reason with the rule.** An instruction with its why lets the model apply it to cases the rule did not name (claude-prompting, Add context to improve performance). Turn bare prohibitions into "do X, because Y".
12. **Absolute words are taken literally.** The model treats an instruction with "never" as absolute; if an action is allowed with care, say so ("ask before deleting files", not "never delete files") (claude-latest-model, Keep caution from piling up).
13. **Remove instructions written to push older models harder.** Lines that tell the model to be more thorough, use tools more, "if in doubt, use X", or always delegate now cause over-exploration, over-triggering and extra subagents (claude-prompting, Overthinking; claude-latest-model, Review prompts designed for earlier models). Remove instructions to "think step by step" or to think less: effort controls thinking now, and prompt text does not stop it (claude-latest-model, Calibrate effort).
14. **Remove instructions to write out reasoning in the response.** On the newest Claude models these can trigger a refusal (`reasoning_extraction`); reasoning belongs in thinking blocks (claude-latest-model, Safeguard refusals).
15. **Cut generic advice the model already follows** (be thorough, write clean code, communicate clearly) and long lists of skills or tools the agent "knows". It costs context on every run and adds nothing (local guidance: no vendor page says this outright; refresh does not change it). Keep what is specific to this agent: its domain rules, its checklist, its deliverable, its known pitfalls.
16. **Prefer the facts over the persona.** A one-sentence role helps (claude-prompting, Give Claude a role); paragraphs of personality, memory claims ("you remember past projects") and invented success metrics do not. Keep the role line, cut the rest unless it changes behaviour.
17. **Review caution that has piled up.** Cautions whose reason no longer holds, blanket approval rules and "stop at the first error" conditions block autonomous work on current models (claude-latest-model, Keep caution from piling up). Keep the confirmation steps for risky or irreversible actions.
18. **Do not add the ownership sentence by default.** "You are the owner of this codebase" makes current Claude models refactor beyond the task (claude-latest-model, Say who owns the code). Add it only to agents whose job is restructuring.

### File hygiene

19. **Frontmatter must load**: `---` on line 1, `name` and `description` present, valid YAML, camelCase field names spelled as the platform documents them (claude-subagents). Flag unknown fields that look like misspelled real ones (`allowed_tools`, `max_turns` in a Claude file, `permission_mode`).
20. **Keep the collection's own metadata.** Fields a repo adds for its own tooling (`version`, `author`, `source`, `division`, `emoji`, `vibe`) are ignored by Claude Code and are fine to keep (local guidance: claude-subagents documents its fields but does not say what happens to others; check this on refresh).
