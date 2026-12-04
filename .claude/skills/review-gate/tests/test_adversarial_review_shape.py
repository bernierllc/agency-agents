"""Run: python3 review-gate/tests/test_adversarial_review_shape.py

Pins the reviewer shape in adversarial-review/SKILL.md (plan P12): one primary reviewer per round,
batched findings, a blocking-severity rule, DESIGN RESET, and the security pass.

Each check asserts a whole load-bearing clause (its direction and its condition) inside its section,
not a vocabulary word. MUTATIONS then edits the SKILL.md text in memory, one rule at a time (reversed,
flipped or deleted), and asserts the checks FAIL for each; a rule whose removal still passes is a gap in
the clauses, and this file fails.
"""
import re
import unittest
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if not (_repo_root / "skills-manifest.json").is_file():  # an installed skill has no adversarial-review beside it
    if __name__ != "__main__":  # unittest discovery: a skipped module, not an import error
        raise unittest.SkipTest("adversarial-review not beside this skill")
    print("skip: adversarial-review not beside this skill")
    raise SystemExit(0)

DOC = (_repo_root / "adversarial-review" / "SKILL.md").read_text(encoding="utf-8")


def section(doc, heading):
    """Lowercased, whitespace-collapsed body of the first heading line containing `heading`, up to the next
    heading of the same or higher level. Returns "" when the heading is missing."""
    m = re.search(rf"^(#+) [^\n]*{re.escape(heading)}[^\n]*\n", doc, re.M)
    if not m:
        return ""
    level = len(m.group(1))
    rest = doc[m.end():]
    nxt = re.search(rf"^#{{1,{level}}} ", rest, re.M)
    body = rest[:nxt.start()] if nxt else rest
    return re.sub(r"\s+", " ", body).lower()


# (section heading, regex over that section's lowercased text). Each regex is a whole rule: the subject,
# the direction and the condition. Written with [^.]* so a clause cannot be satisfied by words from two
# different sentences.
CLAUSES = [
    # (a) one primary, chosen by the fallback chain
    ("Reviewer order", r"one primary independent reviewer per round\.\*\* the primary is the first available reviewer in the order below; the fallback chain is how the primary is chosen when the preferred one is unavailable\."),
    ("Reviewer order", r"a second reviewer never runs in the same round as a tie-break or an extra pair of eyes\."),
    ("Reviewer order", r"required specialists [^.]*run concurrently with the primary and are not second primaries\."),
    # a pending primary is cancelled before the fallback starts (P2, round 1 addendum)
    ("Reviewer order", r"a primary declared unavailable because it has not started is cancelled or conclusively terminated \(in a delegate setup, `task_cancel`\) before the next reviewer in the chain starts, so a late start can never make two primaries on one head"),
    # (g) the two apparent exceptions are named
    ("Reviewer order", r"its threads join the first round's batch [^.]*\. it is never counted as the primary of a later round and never re-requested\."),
    ("Reviewer order", r"\*\*plan / spec prs\*\* are an explicit exception: a local pass first, then the bot's first-head review, as two sequential rounds"),
    ("Plan / spec PRs", r"exception to \"one primary reviewer per round\"[^.]*two sequential rounds"),
    # (b) batching
    ("Batched findings", r"the primary and the specialists finish first\. the author merges their findings into one list, and that list is posted once as inline threads on the same head\."),
    ("Batched findings", r"no reviewer posts a thread mid-round on a head another reviewer in the round has not yet seen\."),
    ("Batched findings", r"one push per round answers the whole batch\."),
    # bot first-head threads are exempt from the no-mid-round rule (P2, round 1)
    ("Batched findings", r"the one exception is the github bot's automatic first-head threads[^.]*cannot be held: the author folds those existing threads into the batch and deduplicates them[^.]*, and does not repost them\."),
    # (c) blocking severity
    ("Severity and convergence", r"\*\*p0/p1 \(blocking\) must name a violated requirement or a concrete failure\.\*\*"),
    ("Severity and convergence", r"a finding with neither is a p2 or a nit and does not block\."),
    ("Severity and convergence", r"done when a round has \*\*no new p0/p1\*\*\."),
    # (d) design reset trigger and outcomes
    ("DESIGN RESET", r"on the third round that raises p0/p1 in the same area, stop reviewing line by line\. write in the pr what requirement the area is failing to meet and why three rounds did not converge, then choose one:"),
    ("DESIGN RESET", r"\(a\) simplify\*\* the area[^.]*\.\s*- \*\*\(b\) split\*\* it into a plan file[^.]*\.\s*- \*\*\(c\) change the requirement\.\*\*"),
    ("DESIGN RESET", r"a design reset is not a waiver: p0/p1 still block, no gate is skipped, and nothing merges automatically\."),
    # (f) dispositions on the current head, with the withdrawal limits
    ("DESIGN RESET", r"the reset ends only when every outstanding p0/p1 from the three rounds has a recorded disposition, verified on the current head \(fixed, or withdrawn by the reviewer with a stated reason\)\."),
    ("DESIGN RESET", r"\"no new p0/p1\" is not enough: it says nothing about the old ones\."),
    # option (c): owner approval, binding, and the three requirements it can never touch
    ("DESIGN RESET", r"option \(c\) needs the written approval of the owner of the requirement being changed, recorded in the pr, and may never remove or weaken a security, merge-gate or contract requirement\."),
    ("DESIGN RESET", r"is changed by that owner, not by the author of the pr that failed it\."),
    # (e) security pass: trigger, concurrency, stable ids, advisory, enforced half, activation, unavailable
    ("Interim builds", r"an interim pr [^.]* with no handover file, no `interim\(hov:<service>-<slug>\)` marker in its seam, or no seam contract test is blocked: raise it as a p1"),
    ("Required specialists", r"it runs in the same round as the primary, not on a later head\."),
    ("Security pass", r"when the diff touches a trust-sensitive surface \([^)]*\), the required concurrent specialist is `nevar-security-review`, if installed\. its findings join the batch with their stable ids and use the severity rule below\."),
    ("Security pass", r"this pass is advisory evidence for the author and the cop\. the enforced half is the security scan lane "),
    ("Security pass", r"it is opt-in and supplies enforcement only when activated, that is, when the default branch carries `\.github/workflows/review-gate-security-scan\.yml`; the activation rules live there, not here\."),
    ("Security pass", r"this skill never reports \"security clean\" from the specialist alone\. scanning that is missing, unavailable or errored is reported as unavailable or not covered, never as clean\."),
    ("Security pass", r"when `nevar-security-review` is not installed, name the security pass as \"not covered\" in the pr's `## review` block; do not skip it silently\."),
]


def failures(doc):
    out = []
    for heading, rx in CLAUSES:
        body = section(doc, heading)
        if not body:
            out.append(f"missing section: {heading}")
        elif not re.search(rx, body):
            out.append(f"{heading}: clause not found: {rx[:90]}")
    # The old cap and the new reset cannot coexist: strings are built from fragments so a repo-wide grep for the
    # old wording does not match this file.
    for frag in ("simplify " + "or plan", "third " + "P0/P1 in the same area"):
        if frag.lower() in doc.lower():
            out.append(f"stale cap wording present: {frag!r}")
    return out


def mutate(doc, old, new):
    assert doc.count(old) == 1, f"mutation target must occur exactly once (stale mutation?): {old!r}"
    return doc.replace(old, new)


# name: (text to replace in SKILL.md, replacement). Every one is a rule deleted or reversed; each must fail.
MUTATIONS = {
    "primary selection reversed to last available": ("is the first available reviewer", "is the last available reviewer"),
    "second reviewer allowed in the same round": ("A second reviewer never runs in the same round", "A second reviewer may run in the same round"),
    "batch finish-first sequencing dropped": ("The primary and the specialists finish first. ", ""),
    "same-head requirement dropped": ("is posted once as inline threads on the same head", "is posted once as inline threads"),
    "no-mid-round-posting rule dropped": ("No reviewer posts a thread mid-round on a head another reviewer in the round has not yet seen. ", ""),
    "one-push-per-round batch rule dropped": ("One push per round answers the whole batch.", ""),
    "pending primary no longer cancelled before fallback": ("is cancelled or conclusively terminated (in a delegate setup, `task_cancel`) before the next reviewer in the chain starts", "may keep running when the next reviewer in the chain starts"),
    "pending primary cancel step dropped": (" A primary declared unavailable because it has not started is cancelled or conclusively terminated (in a delegate setup, `task_cancel`) before the next reviewer in the chain starts, so a late start can never make two primaries on one head or post findings after the batch closed.", ""),
    "bot first-head exemption dropped": (" The one exception is the GitHub bot's automatic first-head threads, which appear straight after PR creation and cannot be held: the author folds those existing threads into the batch and deduplicates them against it, and does not repost them.", ""),
    "bot exemption allows reposting": ("and does not repost them", "and reposts them"),
    "bot exemption no longer folds into the batch": ("the author folds those existing threads into the batch and deduplicates them against it", "the author ignores those existing threads"),
    "blocking severity no longer needs a requirement or failure": ("must name a violated requirement or a concrete failure", "may name a concern"),
    "reset trigger and explanation dropped": ("On the third round that raises P0/P1 in the same area, stop reviewing line by line. Write in the PR what requirement the area is failing to meet and why three rounds did not converge, then choose one:", "Then choose one:"),
    "reset trigger moved to the tenth round": ("On the third round that raises", "On the tenth round that raises"),
    "reset becomes a waiver": ("A design reset is not a waiver: P0/P1 still block, no gate is skipped, and nothing merges automatically.", "A design reset waives the outstanding P0/P1."),
    "current-head verification flipped": ("verified on the current head", "not verified on the current head"),
    "dispositions no longer required on the head": (", verified on the current head (fixed, or withdrawn by the reviewer with a stated reason)", ""),
    "withdrawal no longer restricted to the reviewer": ("withdrawn by the reviewer with a stated reason", "withdrawn by the author"),
    "withdrawal no longer needs a stated reason": ("withdrawn by the reviewer with a stated reason", "withdrawn by the reviewer"),
    "no-new-P0/P1 caveat dropped": (' "No new P0/P1" is not enough: it says nothing about the old ones.', ""),
    "option (c) owner approval flipped": ("needs the written approval of the owner", "does not need the written approval of the owner"),
    "option (c) approval no longer recorded": ("being changed, recorded in the PR, and may never", "being changed, and may never"),
    "option (c) may weaken security": ("and may never remove or weaken a security, merge-gate or contract requirement", "and may weaken a security requirement"),
    "option (c) owner binding dropped": ("is changed by that owner, not by the author of the PR that failed it", "is changed by the author"),
    "interim PR without a handover no longer blocked": ("or no seam contract test is blocked", "or no seam contract test is fine"),
    "interim seam contract test dropped": (", or no seam contract test is blocked", " is blocked"),
    "security trigger dropped": ("When the diff touches a trust-sensitive surface", "When convenient"),
    "security specialist no longer concurrent": ("the required concurrent specialist is", "the optional specialist is"),
    "specialist moved to a later head": ("it runs in the same round as the primary, not on a later head", "it runs on a later head"),
    "stable ids dropped": (" with their stable ids and use the severity rule below", ""),
    "security pass called enforcement": ("This pass is advisory evidence for the author and the cop.", "This pass is the enforcement."),
    "scan lane activation condition dropped": ("it is opt-in and supplies enforcement only when activated, that is, when the default branch carries `.github/workflows/review-gate-security-scan.yml`; the activation rules live there, not here. ", ""),
    "unavailable scanning allowed to read as clean": ("Scanning that is missing, unavailable or errored is reported as unavailable or not covered, never as clean.", "Scanning that is missing is fine."),
    "not-covered reporting dropped": ('name the security pass as "not covered" in the PR\'s `## Review` block; do not skip it silently', "skip it"),
    "stale cap wording reintroduced": ("## Severity and convergence\n", "## Severity and convergence\n\nOn the " + "third P0/P1 in the same area, " + "simplify " + "or plan.\n"),
}

if __name__ == "__main__":
    real = failures(DOC)
    assert not real, "SKILL.md fails its own clauses:\n  " + "\n  ".join(real)
    survived = []
    for name, (old, new) in MUTATIONS.items():
        if not failures(mutate(DOC, old, new)):
            survived.append(name)
    assert not survived, "mutations the clauses did not catch: " + "; ".join(survived)
    print(f"ok ({len(CLAUSES)} clauses, {len(MUTATIONS)} mutations killed)")
