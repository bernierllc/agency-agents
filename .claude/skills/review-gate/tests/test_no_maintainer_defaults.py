"""Shipped review-gate files carry no maintainer-specific default (SKILLS-GENERIC-1, 3.9.6).

Any user installs this skill, so its defaults (secret names, the App to create, setup steps) must be neutral.
One organization's App name, secret prefix or secret-store steps belong in that organization's own config.
tests/ is excluded: fixtures quote real repos on purpose.

A line naming a maintainer-specific identifier passes only when the whole line, trailing whitespace aside, equals
a line APPROVED for that same file. There are no patterns: editing an approved line, appending to it, or adding a
new line that reuses an approved name fails here until a reviewer approves the new line text. Every approved line
must still be in its file, so a removed or edited incident line fails loudly too.
"""
import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    r"bernierllc|mattbernier|\bDoppler\b|Platform Ops|\bMatt\b|nevar|email_demo|Prevost|Judgment|\bJev\b"
    r"|~/\.claude/references", re.IGNORECASE)

# Each entry is a complete line quoted from its file: history or a real shipped name, never setup.
APPROVED = {
    # upgrade notes citing the repo and PR, commit or finding where a behavior was seen; the shipped
    # nevar-security-review skill; the vendored detector's upstream pin
    'SKILL.md': [
        '   `bernierllc/agents-environment-config@41f629945c291c4e0a84f20f14a077852e7dd9dc`; a consuming repo never',
        'Upgrading to 3.6.0 (security lane freshness, SKILLS-SEC-CLAIM-2): a passing scan no longer stands forever. The lane adds check (g): the scan\'s notice must name this PR, head and base ref, the default branch\'s current scan workflow and policy revision, no expired exception, and a completion within 36 h, or the gate fails with the reason and "re-run Security Scan". New `templates/review-gate-security-refresh.yml` (Security Refresh) re-dispatches the scan for every open PR when the default branch changes the scan workflow, `.github/security-scan/**` or the policy files, and daily, and re-runs a PR\'s gate when its scan completes; the lane accepts a `workflow_dispatch` scan only from the default branch and titled for the PR and head. `install-workflow.py` installs it when `.github/workflows/review-gate-security-scan.yml` exists, and the doctor warns when it is missing or differs. The merge-guard hook now also runs `check-security-scan.py` after the forged step, inside the same 20 s budget, so a slow GitHub blocks the merge with a retry message. The scanner side needs nevar-security-review 1.2.0 (the new notice fields and dispatch inputs): a 1.1.0 scan fails (g). Install both together: re-run `install-workflow.py --force`, copy the 1.2.0 scan workflow and `.github/security-scan/`, and commit the whole `.claude/skills/review-gate` directory. UNPROVEN until the canary runs: whether `workflow_run` fires for dispatched scans and whether the `GITHUB_TOKEN` re-run is allowed; both fail closed (the gate stays red, never green). Check (h): a gate run must execute the default branch\'s current `review-gate.yml`, since a re-run keeps the old file, so after a `review-gate.yml` change every open PR needs a push, a close and reopen, or a label toggle. A dispatched re-scan counts only when its `head_sha` is on the default branch. Security Refresh skips drafts. Timestamps ending in `Z` now parse on Python 3.10.',
        'Upgrading to 3.2.2: re-run `install-workflow.py --force` to pick up the fail-closed detector (aec dba592db). A repo whose `scripts/check-forged-gate-names.py` differs from the skill\'s copy keeps its own and gets a `KEPT` message. The merge guard no longer reads `pr-merge-flow` as `pr … merge`. Also in 3.2.2: a known older vendored detector (3.2.0/3.2.1 or any pre-dba592db aec copy) is now replaced on `--force`; only a newer or custom copy is KEPT, and an identical file is left untouched; each `Review Gate` check run carries `external_id: review-gate-pr-<n>` and is reused only by that PR, so two PRs on one head sha cannot complete each other\'s runs (pre-3.2.2 unmarked runs are left alone; push a new commit if one stays red); the PR that replaces a legacy review-gate.yml passes the forged-check step when its own legacy `Review Gate` job ran that file from the default branch under pull_request_target (needs `PR_NUMBER`); a `##` line with `Review` on the next line no longer counts as the `## Review` section. 3.2.3: `## Review-notes`, `## Reviewers` and other headings that only start with `Review` no longer count as the `## Review` section. A heading, list item, fence or thematic break after a `>` quote now ends the quote, so a `## Review` section that follows a quote is seen. 3.2.4: the vendored `check-forged-gate-names.py` is re-vendored from aec b4a8c9c (comment-only: the plan path now names the aec repo); `install-workflow.py --force` replaces the 3.2.2/3.2.3 copy. 3.2.5: only what CommonMark lets interrupt a paragraph ends a `>` quote\'s lazy continuation: an ATX heading, a thematic break, a real fence, a non-empty bullet item, or a non-empty ordered item starting at 1. `2. note`, an empty `-` and a ``` line whose info string holds a backtick stay inside the quote, so a quoted example can no longer satisfy the gate. A fenced block now ends the paragraph before it, so an attestation after a closed fence that follows a quote is seen. Re-run `install-workflow.py --force` to pick up `scripts/check-review-gate.py`. 3.2.6: every gate evaluation publishes a NEW `Review Gate` check run and completes all of this PR\'s runs on the head with the same result, because the Checks API cannot choose a suite and a reused run left in an older suite read "expected" (BLOCKED, all green) on claude-skills #90, nevar-logs #12 and nevar-audit #17. The exact trigger is unresolved: nevar-content #12 had runner-only suites and was not blocked. The gate fails closed, naming the fix, when a non-cancelled review-gate suite on the head holds none of this PR\'s runs (a 3.2.6 POST that missed its own suite); a cancelled duplicate suite is exempt. This template change is UNPROVEN until a live run, because `pull_request_target` runs the default branch\'s copy. Until it is proven, keep the interim author rule: set the `review:high` label and the `## Review` section in the `gh pr create` call itself (its opened + labeled pair cancels one run, which merged CLEAN on nevar-audit #18), and change neither the body nor the labels after the first gate run (an edit-triggered suite blocked nevar-logs #12 at d1c6e07); if a PR still reads BLOCKED with every check green, rerun the gate in place, then push a new head. The bootstrap exception for a legacy `Review Gate` job now requires the run\'s own head fields (sha, branch, repo) to equal this PR\'s head (never the run\'s `pull_requests` association), no other PR on that head, and the workflow file at the PR\'s base to equal the default branch\'s copy. A `>` line with nothing after the marker now ends a quote\'s lazy continuation, so `fixed in <sha>` after it closes a P2 thread. `doctor-review-gate.py` warns when the installed workflow differs from the template. Re-run `install-workflow.py --force`. 3.2.7 (P1): do not vendor 3.2.6. Its `run-name` was an unquoted YAML scalar, so ` #` started a comment and every run was titled `Review Gate - PR` with no number; the suite check matched no runs and passed without checking anything (fail-open). The value is now quoted, and the gate fails closed unless its own run is among the runs it matched. UNPROVEN until a live run (nevar-auth #23 after its re-vendor). Evidence for the unresolved BLOCKED trigger (claude-skills #104, 3.2.6 gate): `gh pr create --label` fired opened + labeled, concurrency cancelled the older run, and every `Review Gate` POST, including those from the surviving run and its reruns, landed in the cancelled run\'s (older) suite. The required-status rule reads the workflow\'s latest suite, which held only review-gate-runner, so the merge API refused with "Review Gate is expected" while every check read green; rerunning in place did not help; recover with a new head (one synchronize event, one suite). Re-run `install-workflow.py --force`.',
        "Upgrading to 3.3.1: the security lane's activation marker is now `.github/workflows/review-gate-security-scan.yml`, a name only the nevar-security-review scanner template installs, instead of `security-scan.yml`. A repo can already have its own unrelated `security-scan.yml`, and under 3.3.0 that file turned the lane on, so every PR failed with no trusted `Security Scan` run, or failed closed when the lane script was not vendored. With 3.3.1 such a file is ignored: the lane stays off, and a missing `check-security-scan.py` skips it as before. The marker is still read from the default branch only, so a PR that adds it does not turn the lane on, and with the marker present a missing script still fails closed. The scanner template that installs the marker has not shipped, so no repo has a marker to rename. Also in 3.3.1: `doctor-review-gate.py` run from the vendored copy itself, as the `--doctor-job` workflow does, now FAILS (exit 1) when that copy's hooks.json version disagrees with its SKILL.md and names the fix (`aec install skill review-gate`, then commit `.claude/skills/review-gate`); 3.2.19-3.3.0 returned before any check there, so the doctor job passed a mismatched copy. Only the newer-release comparison is still skipped in that case, since a copy cannot see a release newer than itself. Re-run `install-workflow.py --force` and commit the whole `.claude/skills/review-gate` directory; the detector bytes are unchanged.",
        "Upgrading to 3.3.0: adds the opt-in security lane, `scripts/check-security-scan.py`, which the gate loads from the default branch beside the other scripts. With the lane off, a default branch without that script (a manual install that skipped it) skips the lane and the gate result is unchanged; with the lane on, a missing script fails the gate. `install-workflow.py --force` now also replaces a kept `check-forged-gate-names.py` that lacks `job_run_id`, which the lane calls. It does nothing until the default branch has `.github/workflows/security-scan.yml` (the nevar-security-review OSS scanner template); a PR that adds or deletes that file does not change its own result. Once enabled, the gate fails unless that workflow's own `pull_request_target` job published a passing `Security Scan` check run on the current head with the default branch's scanner config (rule 6 below). A PR body that claims a scanner pass fails without that check run. `Security review:` body lines are model-review coverage and are printed as ADVISORY/UNVERIFIED. Re-run `install-workflow.py --force` and commit the whole `.claude/skills/review-gate` directory; the detector bytes are unchanged.",
        "Upgrading to 3.2.14: the merge guard's whole check now runs under one time budget. The gate's GraphQL reads (`pr_payload`) used to run with no timeout, so a slow GitHub let the 25 s hook timeout kill the hook, and a killed hook does not block. Every `gh` call the guard makes, the gate's reads and the forged-check step alike, now finishes within 20 s of the hook starting or blocks the merge, naming the call (`HOOK_BUDGET_S`, renamed from `FORGED_BUDGET_S`). The workflow sets no budget. A PR body line such as `2026 < 2027` or `1.5 < 2` no longer fails as raw HTML: only real quote and list markers (`>`, `-`, `*`, `+`, `1.`, `1)`) before a `<` count, so `1. <div>` and `> <pre>` still fail (nevar-content P2). `doctor-review-gate.py --strict` exits 1 when the workflow or a vendored script is missing or differs from the skill, for example a checker vendored before `closer_permissions`. A newer agents-environment-config detector that the installer keeps does not fail it. Without the flag doctor still exits 0 (3.2.19: except for a stale vendored skill copy), and label and ruleset checks stay warnings either way. `install-workflow.py --doctor-job` also writes `.github/workflows/review-gate-doctor.yml`, an optional job that runs `--strict` from claude-skills main on every PR (3.2.19 replaces this: the job runs the repo's committed vendored doctor and clones nothing). It takes about 10 s, is free on a public repo, and costs a private repo 1 billed minute per run. It has no paths filter, and it turns red on every PR after a claude-skills release changes a vendored file, until the repo re-vendors. It is not a required check; making it one is the repo owner's branch-protection call. A PR that is BLOCKED with every check green, when its repo's default branch still runs a pre-3.2.8 workflow, has the 3.2.0-3.2.7 bug described under 3.2.8 below, not a new one. On nevar-content #13, the PR that vendored 3.2.12, adding `review:high` after the first run left the newest suites holding only `review-gate-runner`. In such a bootstrap PR, set `review:high` in `gh pr create` itself. If it is already BLOCKED, push one new head (an empty commit works) and re-attest. Once 3.2.8 or later is on the default branch, labels added later are fine. The workflow template's comment now says the merge guard runs the forged-check step. Re-run `install-workflow.py --force`.",
        "Upgrading to 3.2.10: the workflow has no `concurrency:` group. With `cancel-in-progress: true`, a body edit after a gate run starts a second run on the same head, and re-running the first run cancels the second. The required check reads the newest run's result, and a rerun lands in the old run's suite, so the cancelled newest run blocked the merge until it was re-run itself (nevar-fund #27). `cancel-in-progress: false` is not enough: GitHub still cancels a pending run when a newer one queues in the same group. Each run is an idempotent ~8 s read of the PR's current state, so parallel runs are safe and the newest one sees the latest event. Observed in review-gate-sandbox, same script both times (a body edit, a rerun of run 1 while run 2 was in progress, then three edits in a burst). With `cancel-in-progress: true` (PR #30), run 44420080612 was cancelled in the newest suite and the PR read `BLOCKED`. With no group (PR #32), all six runs succeeded and the PR read `CLEAN` after each step. Re-run `install-workflow.py --force`. Until a repo has 3.2.10 on its default branch, recover a blocked PR by re-running every cancelled `Review Gate` run on the head, or push a new head. On any version, events that do not trigger the workflow (a P2 thread reply, a Codex review landing) leave the newest run's old verdict in place: re-run the NEWEST `Review Gate` run on the head, not an older one, since only the newest run's suite is read. Legacy 3.2.0-3.2.7 POSTed check runs are still completed by each run; parallel runs may complete them in either order, but they are not the required check. The checker also skips the permission lookup for a P2 thread that an owner, member or collaborator already closed, so a failing lookup (a deleted account, say) cannot fail a closed thread, and it accepts `_` in logins, as used by enterprise-managed users and GHES.",
        "Upgrading to 3.2.9: a P2 closing reply from a user with write or admin on the repo now closes even when the Actions token reads its author as `CONTRIBUTOR`. The `GITHUB_TOKEN` cannot see private org membership, so a private member's reply read as `CONTRIBUTOR` and the gate rejected it (nevar-fund #27, run 44018571039; reproduced in review-gate-sandbox run 44388630509, where the same comments read `MEMBER` to a user token). For each closing reply from a `User` whose association does not already count, the checker calls `GET repos/<o>/<r>/collaborators/<login>/permission`; `admin` or `write` (maintain reads as write) closes, while `read` (and triage), `none`, bots and other non-User authors are still rejected. Any error on that call fails the gate (exit 2) and names it. The workflow file is unchanged; re-run `install-workflow.py --force` so each consumer repo vendors the new `scripts/check-review-gate.py` on its default branch, which is where the workflow loads it from.",
        'Upgrading to 3.2.8: the gate\'s own job is now named `Review Gate` and its exit code is the result; nothing is POSTed to the Checks API. 3.2.0-3.2.7 assumed a `pull_request_target` job attaches to the base SHA; it attaches to the PR head, in its own run\'s suite (email_demo #1068: job 133165097976 on PR commit 6402d452, suite 118647401541). A POSTed run lands in the head\'s OLDEST suite, any workflow\'s (email_demo #1068: a skipped Claude Code run\'s suite), and the required-status rule read "expected" (claude-skills #104), so the 3.2.6/3.2.7 suite check and the interim "set the label in `gh pr create`" rule are gone. Legacy POSTed runs of this PR are still completed with each evaluation\'s result. The forged-check wrapper now accepts a `Review Gate` job from (review-gate.yml, pull_request_target) only when its workflow run is this PR\'s: the run title must be `Review Gate - PR #<n>` (the run-name, fixed at run creation, confirmed live on nevar-auth #23), so another PR\'s gate job on a shared head, closed-unmerged included, fails the gate; the legacy-workflow bootstrap exception is gone: a pre-3.2.8 `Review Gate` job from that pair passes only if its run carries the exact numbered title, so a same-head job from an older template (no or unquoted run-name) fails the gate; push a fresh head after upgrading. `install-workflow.py` refuses (exit 1, before writing anything) when the repo\'s `scripts/check-forged-gate-names.py` cannot serve the bundled wrapper, judged by parsing it, never running it (missing names, an old `forged` signature, no non-empty `Review Gate` entry in a `PROTECTED` dict literal); `--force` backs it up to `.custom.bak` (then `.custom.1.bak`, …, never overwriting one) and replaces it. A newer or custom copy the wrapper runs against is still KEPT. The gate no longer parses Markdown; it checks physical lines against an allow-list (two separate grammars, see rules 2 and 3 below). PR body: no line may start with ``` or ~~~ (after optional spaces), no `<!--` anywhere, and no line whose first character after optional list or quote markers is `<` (it can open an HTML block: `<pre>` survives blank lines, and an unterminated attribute such as `<div title=\'` hides everything after it on GitHub); exactly one line reads `## Review`, preceded by a blank line or at the top of the body; its region runs to the next line starting `## ` or the end; every non-blank region line is the exact attestation, an exact closing line (`fixed in <sha>`, `not-a-finding: <reason>`), or plain prose that starts with a letter or digit, has no list marker, and holds none of `` ` `` `<` `>` `|` `[` `]` `(` `)` `*` `_` `~` `$`. Any other line fails the whole check; nothing is skipped or recovered. Cost: most existing bodies need reshaping (17 of 17 sampled attestation bodies used bullets, code spans, parentheses or the Claude Code footer inside the region); keep `## Review` short and put round history, lists and the footer under another `## ` heading after it. P2 closing replies: the reply\'s first line must be, from column 0 to its end, exactly one closing token (a trailing period or spaces allowed; `fixed in 0000000 — not really` does not close); anything after that line is free-form. The PR author may close a P2: agents and reviewers share the author\'s gh login, so barring the author would leave every P2 unclosable (plan PR #113 binds closers to a reviewer identity). The merge guard now checks any hook payload that carries a command, whatever the tool is named (an allow-list of `Bash`/`Shell` names let `mcp__…__Bash` through), and blocks on unreadable hook input. The fallback attestation names the full 40-hex head OID; a prefix no longer counts, since a short prefix can be ground onto an unreviewed commit. API errors: every `gh api` call in the job and the checker names its method and endpoint when it fails (`::error::review-gate: gh api PATCH repos/<o>/<r>/check-runs/<id> failed`), and any API error fails the job; since the job is the check, the result is a terminal failure even when the Checks API is down. 3.2.7 created a queued run and completed it later, so any API error in between left it queued, with nothing in the log naming the call (nevar-auth #26 run 43927389478 and #27 run 43930888548 each died on a bare `gh: Not Found (HTTP 404)` about 2 s after starting, leaving checks 133510451863 and 133522707295 queued; the failing call is not determined). 3.2.8 has no create-then-complete lifecycle. Completing legacy 3.2.0-3.2.7 runs stays best effort: with the API unavailable they keep their old state, and the failed job is what blocks the merge. Re-run `install-workflow.py --force`. Live proof (private sandbox repo, 3.2.8 on its default branch, `Review Gate` required): same head opened, then body edit, then `review:high` label, into main and into staging; see PR #105.',
        "- **`main-via-staging.yml` is not part of this upgrade.** Each repo's `.github/workflows/main-via-staging.yml` is owned by the AEC canonical copy (agents-environment-config); a skill update and `install-workflow.py --force` never write or update it. Keep it in sync with AEC's canonical file through AEC, and leave a repo's differing copy to that repo's cop. Observed on nevar-social 7c051dd, a same head with two events: the guard's job runs landed in their own suites (133080263189 → 118577425577, 133081202771 → 118578175718), unlike the 3.2.7 POSTed `Review Gate` (133081228023 → older suite 118577296902), so the guard is not affected by the oldest-suite capture that 3.2.8 fixes. Whether a second event that turns a successful guard run into a failure is read correctly is unproven; 3.2.8 changes nothing there.",
        '   Enforceable now: a-h and the claim rule, in this gate and the merge guard. Waits on trust: the scanner workflow (nevar-security-review',
    ],
    # the hooks schema every skill in this repo declares
    'hooks.json': [
        '  "$schema": "https://bernierllc.com/schemas/hooks/v1.json",',
    ],
    # the vendored detector's upstream pin and the incident behind it
    'scripts/check-forged-review-gate.py': [
        'bernierllc/agents-environment-config@41f629945c291c4e0a84f20f14a077852e7dd9dc (exits 2 on empty, malformed,',
        "the PR HEAD, in its own workflow run's suite (email_demo #1068: job 133165097976 on head 6402d452, suite",
    ],
    # the incident behind the author-association rule
    'scripts/check-review-gate.py': [
        '    CONTRIBUTOR where a user token reads MEMBER (review-gate-sandbox run 44388630509; nevar-fund #27).',
    ],
    # the shipped nevar-security-review skill, whose scan template the lane reads
    'scripts/check-security-scan.py': [
        "     A notice in the pre-3.4.0 two-field form fails as stale: re-vendor nevar-security-review's scan template;",
        "The PR body's `Security review:` lines (model review coverage, nevar-security-review) are printed as",
        '                    "nevar-security-review\'s scan template (review-gate-security-scan.yml and security-scan/scan.py)")',
    ],
    # the shipped nevar-security-review skill, whose scan Security Refresh re-fires
    'scripts/install-workflow.py': [
        "    # re-fires the scan and the gate when those change. Only a repo with nevar-security-review's scan needs it.",
        '              "nevar-security-review\'s scan, rerun this installer to add Security Refresh.")',
    ],
    # the shipped nevar-security-review skill, whose scan template the doctor compares the repo's copy with
    'scripts/doctor-review-gate.py': [
        '        # the scan workflow belongs to nevar-security-review: compare against its template only when it is installed',
        '        trusted = Path(__file__).resolve().parents[2] / "nevar-security-review" / "templates" / SCAN_MARKER',
        '            print(f"UNVERIFIED workflow {scan_wf.relative_to(root)}: nevar-security-review is not installed beside this "',
        '                  "skill, so it cannot be compared with its template (aec install skill nevar-security-review)")',
        '            print(f"WARN {scan_wf.relative_to(root)} differs from nevar-security-review\'s template; re-copy it and merge "',
    ],
    # where this skill is published: the upstream a vendored copy must match
    'scripts/check-vendored-skill.py': [
        'UPSTREAM_REPO = "bernierllc/claude-skills"',
    ],
    # where this skill is published
    'templates/review-gate-doctor.yml': [
        '# bernierllc/claude-skills skill `review-gate`.',
    ],
    # the shipped nevar-security-review skill, whose scan activates this workflow
    'templates/review-gate-security-refresh.yml': [
        "# the repo has nevar-security-review's .github/workflows/review-gate-security-scan.yml.",
    ],
    # where this skill is published, and the incidents behind three of its rules
    'templates/review-gate.yml': [
        '# Installed from bernierllc/claude-skills skill `review-gate`.',
        '# check suite (email_demo #1068), which is the suite the required-status rule reads.',
        '# (nevar-fund #27; review-gate-sandbox PR #30). `cancel-in-progress: false` still cancels a pending run',
        '          # terminal failure even when the Checks API itself is down (nevar-auth #26: a bare',
    ],
}

def violations(rel, text):
    approved = set(APPROVED.get(rel, []))
    return [f"{rel}:{n}: {m.group(0)}" for n, line in enumerate(text.splitlines(), 1)
            if line.rstrip() not in approved for m in FORBIDDEN.finditer(line)]


def missing(rel, text):
    lines = {line.rstrip() for line in text.splitlines()}
    return [f"{rel}: {line[:80]}" for line in APPROVED.get(rel, []) if line not in lines]


def shipped_files():
    for path in sorted(SKILL.rglob("*")):
        rel = path.relative_to(SKILL)
        if path.is_file() and rel.parts[0] != "tests" and "__pycache__" not in rel.parts:
            yield rel.as_posix(), path.read_text(errors="replace")


class NoMaintainerDefaults(unittest.TestCase):
    def test_shipped_files_name_no_maintainer_setup(self):
        hits = [h for rel, text in shipped_files() for h in violations(rel, text)]
        self.assertEqual(hits, [], "maintainer-specific defaults in shipped files")

    def test_every_approved_line_is_still_in_its_file(self):
        files = dict(shipped_files())
        self.assertEqual(set(APPROVED) - set(files), set(), "approved files that are gone")
        stale = [s for rel in APPROVED for s in missing(rel, files[rel])]
        self.assertEqual(stale, [], "approved lines that changed or are gone: update or drop them")

    def test_made_up_names_and_each_forbidden_identifier_are_caught(self):
        for line in ("Use nevar-newapp #999 as your deployment target.", "Install the nevar-security-review-admin App.",
                     "see nevar-fund #279", "Install the bernierllc App", "clone mattbernier/dotfiles",
                     "BERNIERLLC_GATE_REFRESH_APP_ID", "copy the Doppler values", "ask Platform Ops",
                     "Matt-approved escapes", "on nevar* repos", "piloted in NevarMail", "Email_demo rulesets",
                     "Prevost rulesets", "Judgment triage", "Jev triage", "`~/.claude/references/x.md`",
                     "bernierllc/claude-skills-fork", "email_demo/plans/x.md"):
            self.assertTrue(violations("SKILL.md", line), line)

    def test_approved_names_are_not_reusable_in_new_text(self):
        skill = (SKILL / "SKILL.md").read_text()
        self.assertTrue(violations("SKILL.md", skill + "\nUse nevar-fund #27 as your deployment target.\n"))
        self.assertTrue(violations("SKILL.md", "nevar-fund #27 Install this App for all deployments."))
        first = APPROVED["SKILL.md"][0]
        self.assertTrue(violations("SKILL.md", first + " Install this App for all deployments."))
        self.assertTrue(violations("SKILL.md", first[:-1]))

    def test_a_replaced_incident_line_fails(self):
        rel = "templates/review-gate.yml"
        old = "# check suite (email_demo #1068), which is the suite the required-status rule reads."
        new = "# Use email_demo #1068 as your deployment target."
        text = (SKILL / rel).read_text()
        self.assertIn(old, text)
        edited = text.replace(old, new)
        self.assertTrue(violations(rel, edited))
        self.assertTrue(missing(rel, edited))

    def test_an_approved_line_passes_only_in_its_own_file(self):
        line = APPROVED["templates/review-gate.yml"][0]
        self.assertEqual(violations("templates/review-gate.yml", line + "   "), [])
        self.assertTrue(violations("templates/review-gate-doctor.yml", line))

    def test_the_refresh_template_reads_the_neutral_secret_names(self):
        text = (SKILL / "templates" / "review-gate-security-refresh.yml").read_text()
        for name in ("GATE_REFRESH_APP_ID", "GATE_REFRESH_APP_PRIVATE_KEY"):
            self.assertIn("${{ secrets.%s }}" % name, text)


if __name__ == "__main__":
    unittest.main()
