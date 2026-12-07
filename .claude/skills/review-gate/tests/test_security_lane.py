"""Behavior tests for Review Gate's security lane (check-security-scan.py, 3.3.0; marker name 3.3.1).

Each trust check a-f in the script's docstring has a test here that fails when that check is removed.
The lane runs against a fake `gh` (test_forged_gate.FAKE_GH), so no network and no real repo.
"""
import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_forged_gate  # noqa: E402  (its TestCases stay out of this module's namespace: not run twice)
from test_forged_gate import FAKE_GH, HEAD_SHA, PROVENANCE, SCRIPTS, run_heads  # noqa: E402

LANE = SCRIPTS / "check-security-scan.py"
_spec = importlib.util.spec_from_file_location("check_security_scan", LANE)
lane_module = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(lane_module)
NOW = "2099-01-01T12:00:00+00:00"  # SECURITY_LANE_NOW: the lane's clock, moved forward past every fixture date
DONE = "2099-01-01T11:00:00Z"  # a scan that completed an hour before NOW
SCAN_RUN = ".github/workflows/review-gate-security-scan.yml\tpull_request_target"
TREE = "b" * 40  # the default branch's .github/security-scan tree
PR_TREE = "d" * 40  # the same directory as the PR head has it
ENABLED = [{"name": "review-gate.yml", "type": "file", "sha": "0" * 40},
           {"name": "review-gate-security-scan.yml", "type": "file", "sha": "1" * 40}]
# 3.3.1: a repo's OWN workflow that happens to be named security-scan.yml (mbernier.com has one) is not the marker
OWN_SCAN = [ENABLED[0], {"name": "security-scan.yml", "type": "file", "sha": "2" * 40}]
# main's policy revision as the fake serves it: review-gate.yml listed, scripts/ empty, .claude/ absent
POLICY = lane_module._revision({".github/workflows/review-gate.yml": "0" * 40})


def scan(run_id=700, job_id=None, conclusion="success", status="completed", head=HEAD_SHA,
         started="2026-11-20T10:01:00Z", slug="github-actions", annotations=1, completed=DONE):
    job_id = job_id or 8000 + run_id
    return {"id": 8000 + run_id, "name": "Security Scan", "app": {"slug": slug}, "head_sha": head, "status": status,
            "conclusion": conclusion, "started_at": started, "completed_at": completed, "output": {"annotations_count": annotations},
            "details_url": f"https://github.com/o/r/actions/runs/{run_id}/job/{job_id}"}


def note(outcome="passed", tree=TREE, **over):
    """The scan's one notice; `over` replaces a freshness field (pr, head, base-ref, workflow, policy, exceptions-until)."""
    fields = {"pr": "7", "head": HEAD_SHA, "base-ref": "main", "workflow": "1" * 40, "policy": POLICY,
              "exceptions-until": "none", **{k.replace("_", "-"): v for k, v in over.items()}}
    return {"title": "security-scan", "annotation_level": "notice", "path": ".github",
            "message": f"outcome={outcome} config-tree={tree} " + " ".join(f"{k}={v}" for k, v in fields.items())}


MAIN_SHA = "c" * 40  # the default branch commit a dispatched re-scan ran
GATE_RUN_SHA = "9" * 40  # GITHUB_WORKFLOW_SHA of the gate run; the fake serves review-gate.yml there as main's blob


def dispatch_run(run_id=710, pr=7, head=HEAD_SHA, branch="main", path=SCAN_RUN.split("\t")[0],
                 event="workflow_dispatch", sha=MAIN_SHA):
    """A Security Refresh re-scan: the default branch's scan workflow, titled for PR `pr` @ `head`."""
    return {"id": run_id, "path": path, "event": event, "head_branch": branch, "head_sha": sha,
            "display_title": lane_module.RUN_TITLE.format(pr=pr, head=head)}


def job_of(check, **over):
    """The Actions job GitHub lists for a scanner check run: same id, its run, bound by check_run_url."""
    return {"id": check["id"], "run_id": int(check["details_url"].split("/runs/")[1].split("/")[0]),
            "check_run_url": f"https://api.github.com/repos/o/r/check-runs/{check['id']}",
            **{k: check.get(k) for k in ("status", "conclusion", "started_at", "completed_at", "head_sha")}, **over}


def fixture(checks=None, notes=None, runs=None, body="", contents=None, heads=None, jobs=None, dispatch=()):
    checks = [scan()] if checks is None else checks
    listed = {rid: [] for rid in {"700": 0, **(runs or {})}}
    for c in checks:
        if "/job/" in c["details_url"]:
            listed.setdefault(str(job_of(c)["run_id"]), []).append(job_of(c))
    base = copy.deepcopy(PROVENANCE)
    base["pull"]["body"] = body
    return {**base, "scripts": {}, "check_runs": checks, "dispatch_runs": list(dispatch),
            "runs": {"700": SCAN_RUN, **(runs or {})},
            "run_heads": {"700": run_heads(), **(heads or {})},
            "jobs": {**listed, **(jobs or {})},
            "annotations": {str(c["id"]): (notes or {}).get(c["id"], [note()]) for c in checks},
            "contents": {".github/workflows?ref=main": ENABLED,
                         ".github?ref=main": [{"name": "security-scan", "type": "dir", "sha": TREE}],
                         # what the PR head has: the lane must never read these (trust check f)
                         f".github/workflows?ref={HEAD_SHA}": ENABLED[:1],
                         ".github/workflows?ref=chore/revendor-review-gate": ENABLED[:1],
                         f".github?ref={HEAD_SHA}": [{"name": "security-scan", "type": "dir", "sha": PR_TREE}],
                         ".github?ref=chore/revendor-review-gate": [{"name": "security-scan", "type": "dir", "sha": PR_TREE}],
                         **(contents or {})}}


def lane(fix, sha=HEAD_SHA, args=(), **env_over):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bindir = tmp / "bin"; bindir.mkdir()
        (bindir / "gh").write_text(FAKE_GH); (bindir / "gh").chmod(0o755)
        (tmp / "fixture.json").write_text(json.dumps(fix))
        env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", FAKE_STATE=str(tmp), GH_TOKEN="x",
                   PR_NUMBER="7", REPO="o/r", SHA=sha,
                   **{"DEFAULT_BRANCH": "main", "SECURITY_LANE_NOW": NOW, "GITHUB_ACTIONS": "true", "GITHUB_WORKFLOW_SHA": GATE_RUN_SHA, **env_over})
        proc = subprocess.run([sys.executable, "-I", str(LANE), *args], capture_output=True, text=True, env=env)
        posts = tmp / "posts.log"
        lane.posts = posts.read_text().splitlines() if posts.exists() else []
        return proc.returncode, proc.stdout + proc.stderr


class TrustChecks(unittest.TestCase):
    def test_trusted_passing_scan_passes(self):
        rc, out = lane(fixture())
        self.assertEqual(rc, 0, out)
        self.assertIn("security lane ok", out)

    def test_not_applicable_passes(self):
        rc, out = lane(fixture(notes={8700: [note("not-applicable")]}))
        self.assertEqual(rc, 0, out)

    # (a) workflow ref: a PR's own workflow publishing the name is forged
    def test_a_untrusted_workflow_job_is_forged(self):
        rc, out = lane(fixture(runs={"700": ".github/workflows/pr-scan.yml\tpull_request"}))
        self.assertEqual(rc, 1, out)
        self.assertIn("forged 'Security Scan'", out)

    def test_a_trusted_path_on_another_event_is_forged(self):
        rc, out = lane(fixture(runs={"700": ".github/workflows/review-gate-security-scan.yml\tpull_request"}))
        self.assertEqual(rc, 1, out)

    # (a) a Checks API POST that copies the real job's URL: its id is not that job's id
    def test_a_check_id_must_equal_the_job_id(self):
        rc, out = lane(fixture(checks=[scan(job_id=1234)]))
        self.assertEqual(rc, 1, out)
        self.assertIn("forged", out)

    # (a) SEC-01: a POSTed check PATCHed to point details_url at its own id, under the trusted run
    def test_a_posted_then_patched_check_is_forged(self):
        other = job_of(scan(), id=9999, check_run_url="https://api.github.com/repos/o/r/check-runs/9999")
        rc, out = lane(fixture(jobs={"700": [other]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("forged", out)

    def test_a_job_must_name_this_check_run(self):
        rc, out = lane(fixture(jobs={"700": [job_of(scan(), check_run_url="https://api.github.com/repos/o/r/check-runs/1")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("forged", out)

    def test_a_job_must_belong_to_the_run(self):
        rc, out = lane(fixture(jobs={"700": [job_of(scan(), run_id=701)]}))
        self.assertEqual(rc, 1, out)

    # (a) SEC-02: renaming the newest (failed) check must not let an older success decide
    def test_a_renamed_newest_check_fails(self):
        old = scan(700)
        new = {**scan(701, conclusion="failure", started="2026-11-20T11:00:00Z"), "name": "Renamed"}
        rc, out = lane(fixture(checks=[old, new], runs={"701": SCAN_RUN}, heads={"701": run_heads()},
                               notes={8701: [note("findings")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("named 'Renamed'", out)

    def test_a_unreadable_job_listing_exits_2(self):
        fix = fixture(); del fix["jobs"]["700"]
        self.assertEqual(lane(fix)[0], 2)

    def test_a_api_posted_check_is_never_evidence(self):
        posted = {**scan(), "details_url": "https://github.com/o/r/runs/8700"}
        rc, out = lane(fixture(checks=[posted]))
        self.assertEqual(rc, 1, out)
        self.assertIn("no trusted 'Security Scan' run", out)

    # (a) provenance: the trusted workflow, but another PR's run (another head branch)
    def test_a_another_prs_run_is_not_accepted(self):
        rc, out = lane(fixture(heads={"700": run_heads(head_branch="feat/other")}))
        self.assertEqual(rc, 1, out)
        self.assertIn("not this PR's scan", out)

    # (b) publisher app
    def test_b_other_app_is_rejected(self):
        rc, out = lane(fixture(checks=[scan(slug="some-app")]))
        self.assertEqual(rc, 1, out)
        self.assertIn("not github-actions", out)

    # (c) head sha
    def test_c_scan_on_another_sha_is_rejected(self):
        rc, out = lane(fixture(checks=[scan(head="e" * 40)]))
        self.assertEqual(rc, 1, out)
        self.assertIn("not its run's head", out)

    def test_c_moved_pr_head_exits_2(self):
        rc, out = lane(fixture(), sha="f" * 40)
        self.assertEqual(rc, 2, out)

    # (d) freshness: the newest trusted run decides
    def test_d_older_success_does_not_mask_newer_failure(self):
        old, new = scan(700, started="2026-11-20T10:01:00Z"), scan(701, conclusion="failure", started="2026-11-20T11:00:00Z")
        rc, out = lane(fixture(checks=[old, new], runs={"701": SCAN_RUN}, heads={"701": run_heads()},
                               notes={8701: [note("findings")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("reported findings", out)

    def test_d_newest_in_progress_is_incomplete(self):
        old, new = scan(700), scan(701, status="in_progress", conclusion=None, started="2026-11-20T11:00:00Z")
        rc, out = lane(fixture(checks=[old, new], runs={"701": SCAN_RUN}, heads={"701": run_heads()}))
        self.assertEqual(rc, 1, out)
        self.assertIn("in_progress", out)

    def test_d_status_and_conclusion_come_from_the_job(self):
        rc, out = lane(fixture(jobs={"700": [job_of(scan(), status="in_progress", conclusion=None)]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("in_progress", out)
        rc, out = lane(fixture(jobs={"700": [job_of(scan(), conclusion="failure")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("scanner error", out)

    def test_d_job_started_at_orders_runs(self):
        old, new = scan(700, started="2026-11-20T11:00:00Z"), scan(701, conclusion="failure")
        rc, out = lane(fixture(checks=[old, new], runs={"701": SCAN_RUN}, heads={"701": run_heads()},
                               notes={8701: [note("findings")]},
                               jobs={"700": [job_of(old, started_at="2026-11-20T09:00:00Z")],
                                     "701": [job_of(new, started_at="2026-11-20T10:00:00Z")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("reported findings", out)

    def test_d_a_higher_job_id_does_not_outrank_a_later_start(self):
        late, early = scan(700, conclusion="failure"), scan(701)
        rc, out = lane(fixture(checks=[late, early], runs={"701": SCAN_RUN}, heads={"701": run_heads()},
                               notes={8700: [note("findings")]},
                               jobs={"700": [job_of(late, started_at="2026-11-20T10:00:00Z")],
                                     "701": [job_of(early, started_at="2026-11-20T09:00:00Z")]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("reported findings", out)

    def test_d_a_newer_queued_job_is_incomplete(self):
        done, queued = scan(700), scan(701, status="queued", conclusion=None, started=None)
        rc, out = lane(fixture(checks=[done, queued], runs={"701": SCAN_RUN}, heads={"701": run_heads()}))
        self.assertEqual(rc, 1, out)
        self.assertIn("is queued", out)

    def test_d_a_cancelled_unstarted_job_does_not_outrank_a_later_success(self):
        cancelled, rerun = scan(700, conclusion="cancelled", started=None), scan(701)
        rc, out = lane(fixture(checks=[cancelled, rerun], runs={"701": SCAN_RUN}, heads={"701": run_heads()}))
        self.assertEqual(rc, 0, out)

    def test_d_no_scan_yet_is_incomplete(self):
        rc, out = lane(fixture(checks=[]))
        self.assertEqual(rc, 1, out)
        self.assertIn("Review Gate re-runs", out)

    # (e) digest: the scan must have used the default branch's current config tree
    def test_e_stale_config_tree_is_rejected(self):
        rc, out = lane(fixture(notes={8700: [note(tree="9" * 40)]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("config tree", out)

    def test_e_exactly_one_outcome_annotation(self):
        rc, out = lane(fixture(checks=[scan(annotations=2)], notes={8700: [note(), note()]}))
        self.assertEqual(rc, 1, out)
        rc, out = lane(fixture(checks=[scan(annotations=0)], notes={8700: []}))
        self.assertEqual(rc, 1, out)

    def test_e_outcome_must_agree_with_conclusion(self):
        rc, out = lane(fixture(notes={8700: [note("findings")]}))
        self.assertEqual(rc, 1, out)
        rc, out = lane(fixture(checks=[scan(conclusion="cancelled")]))
        self.assertEqual(rc, 1, out)
        self.assertIn("scanner error", out)

    def test_e_annotation_count_mismatch_exits_2(self):
        rc, out = lane(fixture(checks=[scan(annotations=3)]))
        self.assertEqual(rc, 2, out)

    def test_e_missing_config_dir_fails(self):
        rc, out = lane(fixture(contents={".github?ref=main": []}))
        self.assertEqual(rc, 1, out)

    # (f) base-side: config, activation and validator come from the default branch, never the PR head
    def test_f_pr_side_config_tree_is_not_trusted(self):
        rc, out = lane(fixture(notes={8700: [note(tree=PR_TREE)]}))
        self.assertEqual(rc, 1, out)

    def test_f_pr_deleting_the_workflow_does_not_disable_the_lane(self):
        rc, out = lane(fixture(checks=[]))  # the head lists no review-gate-security-scan.yml; main does
        self.assertEqual(rc, 1, out)

    def test_f_lane_off_when_default_branch_lacks_the_workflow(self):
        rc, out = lane(fixture(checks=[], contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 0, out)
        self.assertIn("not enabled", out)

    def test_f_own_unrelated_security_scan_yml_keeps_the_lane_off(self):
        # its own failing "Security Scan" job is not ours to judge: no marker, no lane
        own = scan(conclusion="failure")
        rc, out = lane(fixture(checks=[own], runs={"700": ".github/workflows/security-scan.yml\tpull_request"},
                               contents={".github/workflows?ref=main": OWN_SCAN}))
        self.assertEqual(rc, 0, out)
        self.assertIn("not enabled", out)

    def test_f_pr_adding_the_marker_does_not_enable_the_lane(self):
        rc, out = lane(fixture(checks=[], contents={".github/workflows?ref=main": ENABLED[:1],
                                                    f".github/workflows?ref={HEAD_SHA}": ENABLED,
                                                    ".github/workflows?ref=chore/revendor-review-gate": ENABLED}))
        self.assertEqual(rc, 0, out)
        self.assertIn("not enabled", out)

    def test_unreadable_listing_exits_2(self):
        fix = fixture(); fix["listing_fails"] = True
        self.assertEqual(lane(fix)[0], 2)
        self.assertEqual(lane(fixture(contents={".github/workflows?ref=main": {"message": "not a list"}}))[0], 2)
        for entry in (None, "garbage", {"type": "file"}):  # a malformed entry never reads as "lane not enabled"
            self.assertEqual(lane(fixture(checks=[], contents={".github/workflows?ref=main": [entry]}))[0], 2, entry)
        capped = [{"name": f"w{i}.yml", "type": "file"} for i in range(1000)]  # review-gate-security-scan.yml may lie past the cap
        self.assertEqual(lane(fixture(checks=[], contents={".github/workflows?ref=main": capped}))[0], 2)


class BodyClaims(unittest.TestCase):
    CLAIM = "## Summary\n\nx\n\n## Review\n\nSecurity scan passed with gitleaks and semgrep clean\n"

    def test_claim_without_the_lane_fails(self):
        rc, out = lane(fixture(checks=[], body=self.CLAIM, contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("claims a scanner pass", out)

    def test_claim_with_a_failing_scan_names_the_claim(self):
        rc, out = lane(fixture(checks=[scan(conclusion="failure")], notes={8700: [note("findings")]}, body=self.CLAIM))
        self.assertEqual(rc, 1, out)
        self.assertIn("claims a scanner pass", out)

    def test_claim_with_a_verified_pass_is_fine(self):
        self.assertEqual(lane(fixture(body=self.CLAIM))[0], 0)

    def test_security_review_line_is_advisory_only(self):
        body = "## Review\n\nSecurity review: nevar-security-review on abc found no P0 or P1\n"
        rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 0, out)
        self.assertIn("ADVISORY/UNVERIFIED", out)

    def test_labelled_claim_outside_review_counts(self):
        body = "Security scan: osv-scanner ok\n\n## Review\n\nFallback review: codex on x — verdict: clean\n"
        rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 1, out)

    # SEC-03: a CR-only body splits into lines as the incumbent gate splits it
    def test_cr_only_newlines_still_find_the_claim(self):
        body = "## Review\r\rSecurity scan: semgrep passed\r"
        rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("claims a scanner pass", out)

    # SKILLS-SEC-CLAIM-2: negation is not parsed (each parser was evaded in review), so a failure report
    # that uses a pass word fails closed and the error says how to reword it
    def test_a_pass_word_counts_even_when_negated(self):
        for line in ("Security scan: semgrep did not pass", "Security scan: gitleaks isn’t clean",
                     "Security scan: gitleaks did not pass but semgrep passed",
                     "Security scan: semgrep not only passed but found zero issues",
                     "Security scan: semgrep did not fail to pass",
                     "Security scan: semgrep found no pass-blocking issues"):
            body = f"## Review\n\n{line}\n"
            rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
            self.assertEqual(rc, 1, (line, out))
            self.assertIn("claims a scanner pass", out)
            self.assertIn("reword it without a pass word", out)

    def test_a_failure_report_without_a_pass_word_is_not_a_claim(self):
        for line in ("Security scan: zizmor failed", "Security scan: semgrep reported 2 findings"):
            body = f"## Review\n\n{line}\n"
            rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
            self.assertEqual(rc, 0, (line, out))

    def test_fallback_attestation_is_not_a_claim(self):
        body = "## Review\n\nFallback review: codex on " + "a" * 40 + " — verdict: clean\n"
        rc, out = lane(fixture(checks=[], body=body, contents={".github/workflows?ref=main": ENABLED[:1]}))
        self.assertEqual(rc, 0, out)


SCAN_PY = Path(__file__).resolve().parents[2] / "nevar-security-review" / "templates" / "security-scan" / "scan.py"
# A consuming repo vendors review-gate without nevar-security-review beside it: skip what needs the producer there.
NO_PRODUCER = "nevar-security-review not beside this skill"
producer = None
if SCAN_PY.is_file():
    _scan_spec = importlib.util.spec_from_file_location("producer_scan", SCAN_PY)
    producer = importlib.util.module_from_spec(_scan_spec); _scan_spec.loader.exec_module(producer)


class ScannerStates(unittest.TestCase):
    """P13: each failing state names its own owner; unavailable scanning is never clean (aec local-security-gate plan)."""

    def failing(self, outcome, conclusion="failure"):
        rc, out = lane(fixture(checks=[scan(conclusion=conclusion)], notes={8700: [note(outcome)]}))
        self.assertEqual(rc, 1, out)
        self.assertNotIn("security lane ok", out)
        return out

    def test_findings_names_findings_and_its_owner_only(self):
        out = self.failing("findings")
        self.assertIn("reported findings (findings: the PR author", out)
        self.assertNotIn("scanner-error", out)
        self.assertNotIn("hosted-scan-refused", out)

    def test_scanner_error_names_its_owner(self):
        out = self.failing("scanner-error")
        self.assertIn("reported scanner-error (scanner-error: the merge owner", out)

    def test_hosted_scan_refused_names_the_spend_owner_not_the_scanner_owner(self):
        out = self.failing("hosted-scan-refused")
        self.assertIn("reported hosted-scan-refused (hosted-scan-refused: the spend owner", out)
        self.assertNotIn("merge owner", out)
        self.assertNotIn("treated as a scanner error", out)

    def test_mixed_states_name_every_failing_state_with_its_owner(self):
        # the notice holds one aggregate by precedence, so the highest-ranked state must name every state it can hide
        out = self.failing("scanner-error")
        for state, owner in (("scanner-error", "merge owner"), ("hosted-scan-refused", "spend owner"), ("findings", "PR author")):
            self.assertIn(f"{state}: the {owner}", out)
        out = self.failing("hosted-scan-refused")
        self.assertIn("findings: the PR author", out)
        self.assertNotIn("merge owner", out)

    def test_the_hosted_state_never_satisfies_passing(self):
        self.assertEqual(lane_module.PASSING, {"passed", "not-applicable"})
        self.assertNotIn("hosted-scan-refused", lane_module.PASSING)
        out = self.failing("hosted-scan-refused", conclusion="success")  # a green job cannot launder a refusal
        self.assertIn("treated as a scanner error", out)
        self.assertIn("outcome hosted-scan-refused", out)

    def test_an_unknown_outcome_token_fails_closed(self):
        for token in ("quota-exceeded", "Findings", "hosted_scan_refused", "vendor-quota", ""):
            with self.subTest(token=token):
                out = self.failing(token)
                self.assertIn("malformed", out)

    def test_missing_stale_and_unreadable_notices_never_pass(self):
        cases = {
            "missing": lane(fixture(checks=[scan(annotations=0)], notes={8700: []})),
            "stale head": lane(fixture(notes={8700: [note(head="e" * 40)]})),
            "unreadable": lane(fixture(checks=[scan(annotations=3)])),
        }
        for name, (rc, out) in cases.items():
            with self.subTest(name):
                self.assertNotEqual(rc, 0, out)
                self.assertNotIn("security lane ok", out)

    @unittest.skipIf(producer is None, NO_PRODUCER)
    def test_the_lane_and_the_producer_agree_on_the_failing_states(self):
        self.assertEqual(tuple(name for name, _ in lane_module.FAILING), producer.FAILING_PRECEDENCE)
        self.assertEqual(set(producer.OUTCOMES), lane_module.PASSING | set(producer.FAILING_PRECEDENCE))
        self.assertEqual(set(producer.PASSING), lane_module.PASSING)
        for outcome in producer.OUTCOMES:
            self.assertRegex(note(outcome)["message"], lane_module.NOTICE)

    def test_no_shipped_template_invokes_a_hosted_scanner(self):
        # activation of a hosted scanner is not this plan's: fragments keep the guard from tripping itself
        vendor = "sn" + "yk"
        root = Path(__file__).resolve().parents[2]
        shipped = [p for d in ("review-gate", "nevar-security-review", "adversarial-review") for p in (root / d).rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
        self.assertTrue(shipped)
        for p in shipped:
            self.assertNotIn(vendor, p.read_text(errors="ignore").lower(), str(p.relative_to(root)))
        self.assertNotIn(vendor, "".join(p.name for p in shipped).lower())


class ActivationGuidance(unittest.TestCase):
    """P13-4: the upgrade note and "Turning the lane on" name enforcement, rollback and the three owners."""

    @classmethod
    def setUpClass(cls):
        text = (Path(__file__).resolve().parents[1] / "SKILL.md").read_text()
        cls.upgrade = text.split("Upgrading to 3.10.0", 1)[1].split("\n\n", 1)[0]
        cls.turning = text.split("Turning the lane on (3.10.0)", 1)[1].split("\n\n", 1)[0]

    def test_activation_is_enforcement_with_no_advisory_mode(self):
        for needle in ("enforcement", "no advisory mode"):
            self.assertIn(needle, self.turning)

    def test_rollback_is_deleting_the_marker(self):
        self.assertIn("deleting that one file", self.turning)
        self.assertIn(".github/workflows/review-gate-security-scan.yml", self.turning)

    def test_the_three_owners_are_named(self):
        for owner in ("PR author", "merge owner", "spend owner"):
            self.assertIn(owner, self.turning)

    def test_upgrade_note_names_the_pairing_and_the_recopy(self):
        self.assertIn("1.4.0", self.upgrade)
        self.assertIn(".github/security-scan/", self.upgrade)
        self.assertIn("hosted-scan-refused", self.upgrade)


class GateWiring(unittest.TestCase):
    """The real review-gate.yml block: the lane loads from the default branch and its failure fails the gate."""
    gate = test_forged_gate.ForgedGateWorkflow.gate

    def test_lane_failure_fails_the_gate(self):
        rc, out = self.gate([], fixture={"contents": {".github/workflows?ref=main": ENABLED}})
        self.assertEqual(rc, 1, out)
        self.assertIn("security lane failed (exit 1)", out)
        self.assertTrue(any("contents/scripts/check-security-scan.py?ref=main" in c for c in self.calls), self.calls)

    def test_lane_pass_keeps_the_gate_green(self):
        # the gate lists its five trusted scripts (sha 5...), so main's policy revision includes them
        scripts = ("check-review-gate.py", "check-forged-gate-names.py", "check-forged-review-gate.py",
                   "check-vendored-skill.py", "check-security-scan.py")
        policy = lane_module._revision({".github/workflows/review-gate.yml": "0" * 40,
                                        **{f"scripts/{n}": "5" * 40 for n in scripts}})
        fix = fixture(notes={8700: [note(policy=policy)]})
        with mock.patch.dict(os.environ, SECURITY_LANE_NOW=NOW):
            rc, out = self.gate([scan()], runs={"700": SCAN_RUN}, fixture={
                "contents": fix["contents"], "annotations": fix["annotations"], "jobs": fix["jobs"],
                "run_heads": {"600": run_heads(), "700": run_heads()}})
        self.assertEqual(rc, 0, out)
        self.assertIn("security lane ok", out)

    def test_missing_lane_script_with_the_lane_off_leaves_the_result_unchanged(self):
        # #145 Codex P1: a manual install that predates check-security-scan.py must not turn every gate red
        rc_present, _ = self.gate([])
        rc, out = self.gate([], missing=("check-security-scan.py",))
        self.assertEqual((rc_present, rc), (0, 0), out)
        self.assertIn("security lane not enabled", out)
        self.assertFalse(any("contents/scripts/check-security-scan.py" in c for c in self.calls), self.calls)

    def test_missing_lane_script_with_the_lane_on_fails_closed(self):
        rc, out = self.gate([], missing=("check-security-scan.py",), fixture={"contents": {".github/workflows?ref=main": ENABLED}})
        self.assertEqual(rc, 1, out)
        self.assertIn("Could not load trusted scripts/check-security-scan.py", out)

    def test_own_security_scan_yml_without_the_marker_skips_a_missing_lane_script(self):
        # 3.3.1: the mbernier.com shape, a re-vendor without the lane script must stay green
        rc, out = self.gate([], missing=("check-security-scan.py",), fixture={"contents": {".github/workflows?ref=main": OWN_SCAN}})
        self.assertEqual(rc, 0, out)
        self.assertIn("security lane not enabled", out)

    def test_a_pr_adding_the_marker_does_not_load_the_lane(self):
        rc, out = self.gate([], missing=("check-security-scan.py",), fixture={"contents": {
            ".github/workflows?ref=main": ENABLED[:1], f".github/workflows?ref={HEAD_SHA}": ENABLED}})
        self.assertEqual(rc, 0, out)
        self.assertFalse(any("contents/scripts/check-security-scan.py" in c for c in self.calls), self.calls)

    def test_a_failed_listing_fails_closed(self):
        for pattern in (r"contents/\.github/workflows\?", r"contents/scripts\?"):
            with self.subTest(pattern=pattern):
                rc, out = self.gate([], missing=("check-security-scan.py",), fixture={"fail": {"pattern": pattern}})
                self.assertEqual(rc, 1, out)
                self.assertIn("to decide the security lane", out)

    def test_an_empty_or_capped_listing_fails_closed(self):
        capped = [{"name": f"w{i}.yml", "type": "file"} for i in range(1000)]
        for body in ({"raw": ""}, {"raw": " \n"}, {"raw": "[] []"}, capped):
            with self.subTest(body=str(body)[:30]):
                rc, out = self.gate([], missing=("check-security-scan.py",), fixture={"contents": {".github/workflows?ref=main": body}})
                self.assertEqual(rc, 1, out)
                self.assertIn("to decide the security lane", out)


class Freshness(unittest.TestCase):
    """(g) a scan stands only for this PR's current head and base and main's current workflow and policy."""

    def stale(self, fix, why):
        rc, out = lane(fix)
        self.assertEqual(rc, 1, out)
        self.assertIn("is stale", out)
        self.assertIn(why, out)
        self.assertIn("Security Refresh", out)

    def test_each_notice_field_must_match(self):
        for over, why in (({"pr": "8"}, "scanned PR #8"), ({"head": "e" * 40}, "@ eeeeeeeeeeee"),
                          ({"base_ref": "staging"}, "now targets 'main'"), ({"workflow": "3" * 40}, "scan workflow blob"),
                          ({"policy": "0" * 64}, "policy revision")):
            with self.subTest(over=over):
                self.stale(fixture(notes={8700: [note(**over)]}), why)

    def test_a_policy_change_on_main_makes_the_scan_stale(self):
        fix = fixture(); fix["scripts"] = {"check-security-scan.py": str(LANE)}  # main now lists the lane script
        self.stale(fix, "policy revision")
        guard = {".claude/skills/review-gate/scripts?ref=main": [{"name": "merge-guard.py", "type": "file", "sha": "6" * 40}]}
        self.stale(fixture(contents=guard), "policy revision")

    def test_a_scan_workflow_change_on_main_makes_the_scan_stale(self):
        moved = [ENABLED[0], {**ENABLED[1], "sha": "4" * 40}]
        self.stale(fixture(contents={".github/workflows?ref=main": moved}), "scan workflow blob")

    def test_an_expired_exception_makes_the_scan_stale(self):
        self.stale(fixture(notes={8700: [note(exceptions_until="2098-12-31")]}), "expired after 2098-12-31")
        self.assertEqual(lane(fixture(notes={8700: [note(exceptions_until="2099-01-01")]}))[0], 0)

    def test_the_clock_only_moves_forward(self):
        # a past SECURITY_LANE_NOW cannot revive an exception that expired before today
        rc, out = lane(fixture(notes={8700: [note(exceptions_until="2026-01-01")]}),
                       SECURITY_LANE_NOW="2000-01-01T00:00:00+00:00")
        self.assertEqual(rc, 1, out)
        self.assertIn("expired after 2026-01-01", out)

    def test_a_naive_clock_override_exits_2(self):
        self.assertEqual(lane(fixture(), SECURITY_LANE_NOW="2099-01-01T12:00:00")[0], 2)

    def test_a_scan_older_than_max_age_is_stale(self):
        self.stale(fixture(checks=[scan(completed="2098-12-30T23:59:59Z")]), "more than 36 h ago")
        self.assertEqual(lane(fixture(checks=[scan(completed="2098-12-31T00:00:01Z")]))[0], 0)

    def test_a_completed_at_without_timezone_is_stale(self):
        self.stale(fixture(checks=[scan(completed="2099-01-01T11:00:00")]), "more than 36 h ago")

    def test_a_pre_3_4_notice_says_re_vendor(self):
        old = {**note(), "message": f"outcome=passed config-tree={TREE}"}
        rc, out = lane(fixture(notes={8700: [old]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("re-vendor nevar-security-review's scan template", out)

    def test_extra_notice_text_is_malformed(self):
        bad = {**note(), "message": note()["message"] + " outcome=passed"}
        rc, out = lane(fixture(notes={8700: [bad]}))
        self.assertEqual(rc, 1, out)
        self.assertIn("malformed", out)


class DispatchRescan(unittest.TestCase):
    """The Security Refresh re-scan: a workflow_dispatch run of main's scan workflow, titled for this PR and head."""

    def rescan(self, run=None, **scan_over):
        check = scan(710, head=MAIN_SHA, started="2026-11-21T10:00:00Z", **scan_over)
        return check, fixture(checks=[scan(), check], dispatch=[run or dispatch_run()],
                              notes={8700: [note(policy="0" * 64)], 8710: [note()]})

    def test_a_fresh_rescan_supersedes_a_stale_scan(self):
        rc, out = lane(fixture(notes={8700: [note(policy="0" * 64)]}))
        self.assertEqual(rc, 1, out)  # the pull_request_target scan alone is stale
        rc, out = lane(self.rescan()[1])
        self.assertEqual(rc, 0, out)
        self.assertIn("security lane ok", out)

    def test_a_rescan_not_titled_for_this_pr_and_head_is_never_evidence(self):
        for run in (dispatch_run(pr=8), dispatch_run(head="e" * 40), dispatch_run(branch="feat/x"),
                    dispatch_run(path=".github/workflows/other.yml"), dispatch_run(event="pull_request")):
            with self.subTest(run=run):
                rc, out = lane(self.rescan(run)[1])
                self.assertEqual(rc, 1, out)
                self.assertIn("forged 'Security Scan' check 8710", out)

    def test_a_rescan_check_must_be_on_its_runs_commit(self):
        _, fix = self.rescan()
        fix["check_runs"][1]["head_sha"] = HEAD_SHA  # the job says main's commit, the check run the PR head
        rc, out = lane(fix)
        self.assertEqual(rc, 1, out)
        self.assertIn("not its run's head cccccccccccc", out)

    def test_a_rescan_notice_must_name_this_pr_and_head(self):
        check, fix = self.rescan()
        fix["annotations"][str(check["id"])] = [note(head="e" * 40)]
        rc, out = lane(fix)
        self.assertEqual(rc, 1, out)
        self.assertIn("is stale", out)

    def test_a_failing_rescan_fails(self):
        check, fix = self.rescan(conclusion="failure")
        fix["annotations"][str(check["id"])] = [note("findings")]
        rc, out = lane(fix)
        self.assertEqual(rc, 1, out)
        self.assertIn("reported findings", out)


    def test_a_rescan_head_must_be_on_the_default_branch(self):
        """A writer can dispatch the scan from any commit and title it freely: its head_sha must be main's tip or behind it."""
        for status, rc_want in (("identical", 0), ("behind", 0), ("ahead", 1), ("diverged", 1)):
            with self.subTest(status=status):
                fix = {**self.rescan()[1], "branch_tip": "e" * 40, "compare": {MAIN_SHA: status}}
                rc, out = lane(fix)
                self.assertEqual(rc, rc_want, out)
                if rc_want:
                    self.assertIn("forged 'Security Scan' check 8710", out)

    def test_a_default_branch_with_a_slash_is_read_encoded(self):
        """claude-skills#169: `branches/release/v1` is a 404, so the tip read must send `release%2Fv1`."""
        fix = self.rescan(run=dispatch_run(branch="release/v1"))[1]
        fix["contents"] = {k.replace("?ref=main", "?ref=release%2Fv1"): v for k, v in fix["contents"].items()}
        rc, out = lane(fix, DEFAULT_BRANCH="release/v1")
        self.assertEqual(rc, 0, out)
        self.assertIn("security lane ok", out)

    def test_an_unreadable_ancestry_check_fails_closed(self):
        rc, out = lane({**self.rescan()[1], "compare_fails": True})
        self.assertEqual(rc, 2, out)


class GateWorkflowFile(unittest.TestCase):
    """Check h: a re-run keeps its original review-gate.yml, so a run whose file is not main's current one fails."""

    STALE = {f".github/workflows/review-gate.yml?ref={GATE_RUN_SHA}": {"type": "file", "sha": "e" * 40}}

    def test_a_run_of_an_old_review_gate_yml_fails(self):
        rc, out = lane(fixture(contents=self.STALE))
        self.assertEqual(rc, 1, out)
        self.assertIn("a re-run keeps its original workflow file", out)
        self.assertIn("toggle a label", out)

    def test_a_gate_run_without_a_workflow_sha_fails_closed(self):
        for bad in ("", "not-a-sha", "A" * 40, "9" * 39):
            with self.subTest(bad=bad):
                rc, out = lane(fixture(), GITHUB_WORKFLOW_SHA=bad)
                self.assertEqual(rc, 2, out)

    def test_an_unreadable_blob_at_the_workflow_sha_fails_closed(self):
        rc, out = lane(fixture(contents={f".github/workflows/review-gate.yml?ref={GATE_RUN_SHA}": None}))
        self.assertEqual(rc, 2, out)

    def test_the_gate_step_leaves_the_runner_variables_alone(self):
        """(h) reads the runner's own GITHUB_ACTIONS and GITHUB_WORKFLOW_SHA; a YAML env override would forge them."""
        gate = Path(__file__).resolve().parents[1] / "templates" / "review-gate.yml"
        for step in yaml.safe_load(gate.read_text())["jobs"]["gate"]["steps"]:
            self.assertFalse({"GITHUB_ACTIONS", "GITHUB_WORKFLOW_SHA"} & set(step.get("env", {})), step["name"])

    def test_outside_actions_it_is_skipped(self):
        rc, out = lane(fixture(contents=self.STALE), GITHUB_ACTIONS="")
        self.assertEqual(rc, 0, out)

    def test_a_disabled_lane_never_reads_it(self):
        rc, out = lane(fixture(contents={".github/workflows?ref=main": ENABLED[:1], **self.STALE}))
        self.assertEqual(rc, 0, out)


class Timestamps(unittest.TestCase):
    """GitHub writes a trailing Z, which datetime.fromisoformat rejects before Python 3.11."""

    class Py310(lane_module.datetime):
        """fromisoformat as Python 3.10 has it: a trailing Z is an error. CI runs 3.12, which accepts it."""

        @classmethod
        def fromisoformat(cls, text):
            if text.endswith("Z"):
                raise ValueError(f"Invalid isoformat string: {text!r}")
            return super().fromisoformat(text)

    def test_z_parses_as_utc(self):
        with mock.patch.object(lane_module, "datetime", self.Py310):
            self.assertEqual(lane_module._time("2099-01-01T12:00:00Z").utcoffset().total_seconds(), 0)

    def test_a_z_clock_override_works(self):
        with mock.patch.object(lane_module, "datetime", self.Py310), \
                mock.patch.dict(os.environ, {"SECURITY_LANE_NOW": "2099-01-01T12:00:00Z"}):
            self.assertEqual(lane_module.now_utc().year, 2099)
        rc, out = lane(fixture(), SECURITY_LANE_NOW="2099-01-01T12:00:00Z")
        self.assertEqual(rc, 0, out)


class PolicyRevision(unittest.TestCase):
    """--policy-revision (the scan workflow's step) and the lane's remote revision agree on the same blobs."""

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def test_local_revision_matches_the_remote_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.git(repo, "init", "-q")
            blobs = {}
            for path in (".github/workflows/review-gate.yml", "scripts/check-security-scan.py"):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(f"{path}\n")
            (repo / "scripts/check-review-gate.py").symlink_to("check-security-scan.py")  # not a regular file: "-"
            (repo / "scripts/unrelated.py").write_text("x\n")
            self.git(repo, "add", "-A")
            self.git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")
            for path in (".github/workflows/review-gate.yml", "scripts/check-security-scan.py"):
                blobs[path] = self.git(repo, "rev-parse", f"HEAD:{path}")
            rc, out = lane({}, args=("--policy-revision", str(repo)))
            self.assertEqual((rc, out.strip()), (0, lane_module._revision(blobs)))
            # the same blobs served through the Contents API give the same revision the lane checks
            fix = fixture(notes={8700: [note(policy=out.strip())]},
                          contents={".github/workflows?ref=main": [{**ENABLED[0], "sha": blobs[".github/workflows/review-gate.yml"]}, ENABLED[1]],
                                    # check h: this gate run executes main's current review-gate.yml
                                    f".github/workflows/review-gate.yml?ref={GATE_RUN_SHA}":
                                        {"type": "file", "sha": blobs[".github/workflows/review-gate.yml"]}})
            fix["scripts"] = {"check-security-scan.py": str(LANE)}
            fix["script_shas"] = {"check-security-scan.py": blobs["scripts/check-security-scan.py"]}
            self.assertEqual(lane(fix)[0], 0)

    def test_not_a_checkout_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out = lane({}, args=("--policy-revision", tmp))
            self.assertEqual(rc, 2, out)
            self.assertIn("could not compute the policy revision", out)

    def test_unknown_arguments_exit_2(self):
        self.assertEqual(lane(fixture(), args=("--bogus",))[0], 2)


class RemotePolicyAbsence(unittest.TestCase):
    """remote_policy() reads a 404 on a policy directory as absent only when the repository root lists at the same ref
    (the rule _workflows() already had); GitHub also 404s an unknown ref and a token without access."""

    class W:
        """The slice of the gate module that remote_policy() uses; `served` maps a contents path to a listing or an HTTP status."""
        class Ambiguous(Exception):
            pass

        def __init__(self, served):
            self.served = served

        def _api_json(self, path, *args):
            served = self.served.get(path.split("/contents/", 1)[1].split("?")[0])
            if isinstance(served, int):
                raise self.Ambiguous(f"gh: error (HTTP {served})")
            return served

        @staticmethod
        def _text(entry, key):
            return entry[key]

    def revision(self, served):
        return lane_module.remote_policy(self.W(served), "o/r", "main")

    def test_a_directory_404_with_an_unreadable_root_is_ambiguous(self):
        # the "all policy files absent" revision would otherwise come from a bad ref or a token with no access
        with self.assertRaises(self.W.Ambiguous):
            self.revision({"": 404, ".github/workflows": 404, "scripts": 404, ".claude/skills/review-gate/scripts": 404})

    def test_a_directory_404_with_a_root_that_is_not_a_listing_is_ambiguous(self):
        with self.assertRaises(self.W.Ambiguous):
            self.revision({"": {"message": "moved"}, ".github/workflows": 404, "scripts": 404, ".claude/skills/review-gate/scripts": 404})

    def test_a_missing_directory_with_a_readable_root_is_absent(self):
        absent = {"": [{"name": "README.md", "type": "file", "sha": "0" * 40}], ".github/workflows": 404, "scripts": 404, ".claude/skills/review-gate/scripts": 404}
        self.assertEqual(self.revision(absent), lane_module._revision({}))

    def test_a_missing_directory_with_a_full_size_root_is_absent(self):
        root = [{"name": f"f{i}", "type": "file", "sha": "0" * 40} for i in range(1000)]  # the probe is not capped
        self.assertEqual(self.revision({"": root, ".github/workflows": 404, "scripts": 404, ".claude/skills/review-gate/scripts": 404}),
                         lane_module._revision({}))

    def test_other_errors_on_a_policy_directory_are_ambiguous(self):
        with self.assertRaises(self.W.Ambiguous):
            self.revision({"": [{"name": "a", "type": "file", "sha": "0" * 40}], ".github/workflows": 502, "scripts": 502, ".claude/skills/review-gate/scripts": 502})

    def test_a_policy_directory_at_the_entry_cap_is_ambiguous(self):
        full = [{"name": f"f{i}", "type": "file", "sha": "0" * 40} for i in range(1000)]
        with self.assertRaises(self.W.Ambiguous):
            self.revision({"": full, ".github/workflows": full, "scripts": full, ".claude/skills/review-gate/scripts": full})

    def test_the_lane_exits_2_when_a_policy_directory_404s_and_the_root_is_unreadable(self):
        # the workflows listing reads fine (no root probe there), so the policy revision's own read must fail closed
        fix = fixture(contents={"?ref=main": {"http": 404}})
        rc, out = lane(fix)
        self.assertEqual(rc, 2, out)


GATE_RUN = ".github/workflows/review-gate.yml\tpull_request_target"
REFRESH = Path(__file__).resolve().parents[1] / "templates" / "review-gate-security-refresh.yml"


def refresh_fixture(gate_runs=None, open_pulls=None, **extra):
    fix = fixture()
    fix["pull"]["state"] = "open"
    gate_runs = {"650": {"display_title": "Review Gate - PR #7", "status": "completed",
                         "created_at": "2026-11-21T10:00:00Z"}} if gate_runs is None else gate_runs
    fix["runs"].update({i: GATE_RUN for i in gate_runs})
    fix["run_meta"] = gate_runs
    fix["open_pulls"] = [{"number": 7, "head": {"sha": HEAD_SHA}}] if open_pulls is None else open_pulls
    return {**fix, **extra}


class Refresh(unittest.TestCase):
    """--refresh, the Security Refresh workflow's body, against the fake gh; posts.log holds its POSTs."""

    def refresh(self, fix, event="push", title=""):
        rc, out = lane(fix, args=("--refresh",), EVENT=event, TITLE=title)
        return rc, out, lane.posts

    def test_push_dispatches_a_rescan_and_reruns_the_gate(self):
        rc, out, posts = self.refresh(refresh_fixture())
        self.assertEqual(rc, 0, out)
        dispatch = next(p for p in posts if "/dispatches" in p)
        self.assertIn("actions/workflows/review-gate-security-scan.yml/dispatches", dispatch)
        for field in ("ref=main", "inputs[pr]=7", f"inputs[head]={HEAD_SHA}"):
            self.assertIn(field, dispatch.split())
        self.assertIn("api repos/o/r/actions/runs/650/rerun -X POST", posts)

    def test_the_newest_gate_run_of_this_pr_is_rerun(self):
        runs = {"650": {"display_title": "Review Gate - PR #7", "status": "completed", "created_at": "2026-11-21T10:00:00Z"},
                "651": {"display_title": "Review Gate - PR #7", "status": "completed", "created_at": "2026-11-21T11:00:00Z"},
                "652": {"display_title": "Review Gate - PR #8", "status": "completed", "created_at": "2026-11-21T12:00:00Z"}}
        rc, out, posts = self.refresh(refresh_fixture(runs))
        self.assertEqual(rc, 0, out)
        self.assertEqual([p for p in posts if "/rerun" in p], ["api repos/o/r/actions/runs/651/rerun -X POST"])

    def test_a_running_gate_run_is_left_to_the_scan_on_push(self):
        runs = {"650": {"display_title": "Review Gate - PR #7", "status": "in_progress", "created_at": "2026-11-21T10:00:00Z"}}
        rc, out, posts = self.refresh(refresh_fixture(runs))
        self.assertEqual(rc, 0, out)
        self.assertFalse([p for p in posts if "/rerun" in p], posts)
        self.assertIn("still running", out)

    def test_a_refused_rerun_fails_and_names_the_pr(self):
        rc, out, _ = self.refresh(refresh_fixture(post_fails=[r"/rerun"]))
        self.assertEqual(rc, 1, out)
        self.assertIn("PR #7: its Review Gate run 650 could not be re-run", out)
        self.assertIn("close and reopen that PR", out)

    def test_a_draft_is_skipped(self):
        rc, out, posts = self.refresh(refresh_fixture(open_pulls=[{"number": 7, "head": {"sha": HEAD_SHA}, "draft": True}]))
        self.assertEqual(rc, 0, out)
        self.assertEqual(posts, [])
        self.assertIn("PR #7 is a draft; skipped", out)

    def test_a_refused_dispatch_fails_and_skips_that_prs_rerun(self):
        two = [{"number": 7, "head": {"sha": HEAD_SHA}}, {"number": 8, "head": {"sha": "e" * 40}}]
        runs = {"650": {"display_title": "Review Gate - PR #7", "status": "completed", "created_at": "2026-11-21T10:00:00Z"},
                "660": {"display_title": "Review Gate - PR #8", "status": "completed", "created_at": "2026-11-21T10:00:00Z"}}
        rc, out, posts = self.refresh(refresh_fixture(runs, two, post_fails=[r"inputs\[pr\]=7 "]))
        self.assertEqual(rc, 1, out)
        self.assertIn("PR #7: Security Scan could not be dispatched", out)
        self.assertNotIn("api repos/o/r/actions/runs/650/rerun -X POST", posts)
        self.assertIn("api repos/o/r/actions/runs/660/rerun -X POST", posts)  # the other PR still refreshed

    def test_no_gate_run_fails(self):
        rc, out, _ = self.refresh(refresh_fixture({}))
        self.assertEqual(rc, 1, out)
        self.assertIn("no Review Gate run to re-run", out)

    def test_workflow_run_reruns_the_scanned_prs_gate_after_it_finishes(self):
        runs = {"650": {"display_title": "Review Gate - PR #7", "status": ["in_progress", "completed"],
                        "created_at": "2026-11-21T10:00:00Z"}}
        rc, out, posts = self.refresh(refresh_fixture(runs), "workflow_run", lane_module.RUN_TITLE.format(pr=7, head=HEAD_SHA))
        self.assertEqual(rc, 0, out)
        self.assertEqual(posts, ["api repos/o/r/actions/runs/650/rerun -X POST"])

    def test_workflow_run_of_something_else_does_nothing(self):
        for title in ("Security Scan - PR #7 @ main; rm -rf /", "anything", ""):
            with self.subTest(title=title):
                rc, out, posts = self.refresh(refresh_fixture(), "workflow_run", title)
                self.assertEqual((rc, posts), (0, []), out)
                self.assertNotIn("rm -rf", out)  # never echoed

    def test_workflow_run_for_a_moved_or_closed_pr_does_nothing(self):
        moved = lane_module.RUN_TITLE.format(pr=7, head="e" * 40)
        rc, out, posts = self.refresh(refresh_fixture(), "workflow_run", moved)
        self.assertEqual((rc, posts), (0, []), out)
        fix = refresh_fixture(); fix["pull"]["state"] = "closed"
        rc, out, posts = self.refresh(fix, "workflow_run", lane_module.RUN_TITLE.format(pr=7, head=HEAD_SHA))
        self.assertEqual((rc, posts), (0, []), out)

    def test_missing_env_exits_2(self):
        self.assertEqual(lane(refresh_fixture(), args=("--refresh",))[0], 2)  # no EVENT

    def nudged(self, fix, event="push", token="app-token"):
        rc, out = lane(fix, args=("--refresh",), EVENT=event, TITLE="", **({"NUDGE_TOKEN": token} if token else {}))
        return rc, out, [p for p in lane.posts if "/labels" in p]

    def test_push_with_an_app_token_toggles_the_label_as_the_app(self):
        rc, out, labels = self.nudged(refresh_fixture())
        self.assertEqual(rc, 0, out)
        self.assertEqual(labels, ["api -X POST repos/o/r/issues/7/labels -f labels[]=review:refresh as=app-token",
                                  "api -X DELETE repos/o/r/issues/7/labels/review:refresh as=app-token"])  # not GH_TOKEN
        self.assertNotIn("app-token", out)  # never echoed

    def test_push_without_an_app_token_warns_and_toggles_nothing(self):
        rc, out, labels = self.nudged(refresh_fixture(), token="")
        self.assertEqual((rc, labels), (0, []), out)
        self.assertIn("no App token", out)

    def test_only_a_push_nudges(self):
        for event in ("schedule", "workflow_run"):
            with self.subTest(event=event):
                title = lane_module.RUN_TITLE.format(pr=7, head=HEAD_SHA) if event == "workflow_run" else ""
                rc, out = lane(refresh_fixture(), args=("--refresh",), EVENT=event, TITLE=title, NUDGE_TOKEN="app-token")
                self.assertEqual((rc, [p for p in lane.posts if "/labels" in p]), (0, []), out)
                self.assertNotIn("no App token", out)

    def test_a_draft_is_not_nudged(self):
        rc, out, labels = self.nudged(refresh_fixture(open_pulls=[{"number": 7, "head": {"sha": HEAD_SHA}, "draft": True}]))
        self.assertEqual((rc, labels), (0, []), out)

    def test_a_refused_label_toggle_fails_and_names_the_pr(self):
        rc, out, _ = self.nudged(refresh_fixture(post_fails=[r"labels\[\]="]))
        self.assertEqual(rc, 1, out)
        self.assertIn("PR #7: the POST of label review:refresh was refused", out)
        self.assertIn("close and reopen that PR", out)

    def test_a_refused_label_removal_fails_so_a_stuck_label_is_seen(self):
        rc, out, labels = self.nudged(refresh_fixture(post_fails=[r"-X DELETE"]))
        self.assertEqual(rc, 1, out)
        self.assertIn("PR #7: the DELETE of label review:refresh was refused", out)

    def test_a_removal_that_finds_the_label_already_gone_is_a_success(self):
        # overlapping pushes interleave POST, POST, DELETE, DELETE: the second DELETE is a 404
        rc, out, _ = self.nudged(refresh_fixture(post_404=[r"-X DELETE"]))
        self.assertEqual(rc, 0, out)

    def test_a_removal_404_that_is_not_the_label_is_still_a_failure(self):
        rc, out, _ = self.nudged(refresh_fixture(post_fails=[r"-X DELETE"]))  # fake answers 403 here
        self.assertEqual(rc, 1, out)
        rc, out, _ = self.nudged(refresh_fixture(post_not_found=[r"-X DELETE"]))  # a PR or repo the token lost
        self.assertEqual(rc, 1, out)
        self.assertIn("PR #7: the DELETE of label review:refresh was refused", out)

    def test_a_refused_dispatch_skips_the_nudge(self):
        rc, out, labels = self.nudged(refresh_fixture(post_fails=[r"inputs\[pr\]=7 "]))
        self.assertEqual((rc, labels), (1, []), out)

    # P11d case 3: a head pushed with GITHUB_TOKEN starts no Review Gate run, so nothing exists to re-run. The
    # App's label toggle is the only thing that starts one, on every event that finds the head without a run.
    TOGGLE = ["api -X POST repos/o/r/issues/7/labels -f labels[]=review:refresh as=app-token",
              "api -X DELETE repos/o/r/issues/7/labels/review:refresh as=app-token"]

    def event_title(self, event):
        return lane_module.RUN_TITLE.format(pr=7, head=HEAD_SHA) if event == "workflow_run" else ""

    def test_a_head_with_no_gate_run_is_nudged_on_every_event_that_finds_it(self):
        for event in ("push", "schedule", "workflow_run"):
            with self.subTest(event=event):
                rc, out = lane(refresh_fixture({}), args=("--refresh",), EVENT=event, TITLE=self.event_title(event),
                               NUDGE_TOKEN="app-token")
                self.assertEqual(rc, 0, out)
                self.assertEqual([p for p in lane.posts if "/labels" in p], self.TOGGLE)  # once, never twice
                self.assertNotIn("no Review Gate run to re-run", out)
                self.assertFalse([p for p in lane.posts if "/rerun" in p])

    def test_a_head_with_no_gate_run_and_no_app_token_fails_and_names_the_cause(self):
        for event in ("push", "schedule", "workflow_run"):
            with self.subTest(event=event):
                rc, out = lane(refresh_fixture({}), args=("--refresh",), EVENT=event, TITLE=self.event_title(event))
                self.assertEqual(rc, 1, out)
                self.assertIn("PR #7: it has no Review Gate run to re-run", out)
                self.assertIn("GITHUB_TOKEN", out)
                self.assertIn("no App token", out)
                self.assertEqual([p for p in lane.posts if "/labels" in p], [])

    def test_a_finished_scan_of_a_draft_with_no_gate_run_nudges_nothing(self):
        fix = refresh_fixture({})
        fix["pull"]["draft"] = True  # the live PR the workflow_run branch fetches
        rc, out = lane(fix, args=("--refresh",), EVENT="workflow_run", TITLE=self.event_title("workflow_run"),
                       NUDGE_TOKEN="app-token")
        self.assertEqual((rc, lane.posts), (0, []), out)
        self.assertIn("PR #7 is a draft; skipped", out)

    def test_a_head_that_has_a_gate_run_is_still_only_nudged_on_a_push(self):
        for event in ("schedule", "workflow_run"):
            with self.subTest(event=event):
                rc, out = lane(refresh_fixture(), args=("--refresh",), EVENT=event, TITLE=self.event_title(event),
                               NUDGE_TOKEN="app-token")
                self.assertEqual((rc, [p for p in lane.posts if "/labels" in p]), (0, []), out)


class RefreshWorkflow(unittest.TestCase):
    """The real review-gate-security-refresh.yml: its triggers and its run block against the fake gh."""

    def test_push_paths_are_the_policy_files_plus_the_scan_config(self):
        on = yaml.safe_load(REFRESH.read_text())[True]  # YAML 1.1 reads the `on` key as True
        self.assertEqual(sorted(on["push"]["paths"]), sorted([*lane_module.POLICY_FILES, ".github/security-scan/**",
                                                              ".github/workflows/review-gate-security-scan.yml"]))
        self.assertEqual(on["workflow_run"], {"workflows": ["Security Scan"], "types": ["completed"]})
        self.assertIn("schedule", on)

    def test_least_privilege_and_no_expressions_in_run(self):
        doc = yaml.safe_load(REFRESH.read_text())
        self.assertEqual(doc["permissions"], {})
        job = doc["jobs"]["refresh"]
        self.assertEqual(job["permissions"], {"actions": "write", "contents": "read", "pull-requests": "read"})
        self.assertNotIn("concurrency", doc)
        for step in job["steps"]:
            self.assertNotIn("${{", step.get("run", ""))

    def test_the_app_token_is_minted_on_a_push_only_from_a_pinned_action_with_pull_request_write_only(self):
        job = yaml.safe_load(REFRESH.read_text())["jobs"]["refresh"]
        mint = next(st for st in job["steps"] if st.get("id") == "app")
        self.assertRegex(mint["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")  # a full sha, never a tag
        self.assertEqual(mint["with"], {"app-id": "${{ secrets.GATE_REFRESH_APP_ID }}",
                                        "private-key": "${{ secrets.GATE_REFRESH_APP_PRIVATE_KEY }}",
                                        "permission-pull-requests": "write"})  # no owner/repositories: this repo only
        # every event that can find a head with no gate run (push, schedule, workflow_run), never gated on the event:
        # the job runs default-branch code only and checks nothing out from a PR
        self.assertEqual(mint["if"], "env.HAS_GATE_REFRESH_APP == 'true'")
        self.assertEqual(job["permissions"]["pull-requests"], "read")  # the job's own token stays read-only
        run = next(st for st in job["steps"] if "run" in st)
        self.assertEqual(run["env"]["NUDGE_TOKEN"], "${{ steps.app.outputs.token }}")
        self.assertEqual(run["env"]["GH_TOKEN"], "${{ github.token }}")  # dispatch and re-run keep the job token

    def run_block(self, fix, event="push", title="", missing=()):
        run = next(st for st in yaml.safe_load(REFRESH.read_text())["jobs"]["refresh"]["steps"] if "run" in st)["run"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bindir = tmp / "bin"; bindir.mkdir()
            (bindir / "gh").write_text(FAKE_GH); (bindir / "gh").chmod(0o755)
            fix = {**fix, "scripts": {n: str(SCRIPTS / n) for n in
                                      ("check-security-scan.py", "check-forged-review-gate.py", "check-forged-gate-names.py")
                                      if n not in missing}}
            (tmp / "fixture.json").write_text(json.dumps(fix))
            work = tmp / "job"; work.mkdir()
            env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", FAKE_STATE=str(tmp), GH_TOKEN="x",
                       REPO="o/r", EVENT=event, TITLE=title, SECURITY_LANE_NOW=NOW, GITHUB_ACTIONS="true",
                       GITHUB_WORKFLOW_SHA="9" * 40)
            proc = subprocess.run(["bash", "-c", run.replace("/tmp/", f"{work}/")], capture_output=True, text=True, env=env)
            posts = tmp / "posts.log"
            return proc.returncode, proc.stdout + proc.stderr, posts.read_text().splitlines() if posts.exists() else []

    def test_the_run_block_loads_main_scripts_and_refreshes(self):
        rc, out, posts = self.run_block(refresh_fixture())
        self.assertEqual(rc, 0, out)
        self.assertEqual(len([p for p in posts if "/dispatches" in p and "ref=main" in p]), 1, posts)
        self.assertIn("api repos/o/r/actions/runs/650/rerun -X POST", posts)

    def test_a_missing_script_fails_closed(self):
        rc, out, posts = self.run_block(refresh_fixture(), missing=("check-forged-gate-names.py",))
        self.assertNotEqual(rc, 0, out)
        self.assertEqual(posts, [])


class MergeGuardSecurityLane(unittest.TestCase):
    """merge-guard runs the lane itself before a merge (not only CI's gate run), failing closed."""

    def guard(self, fix, head=HEAD_SHA, budget=None, **env_over):
        spec = importlib.util.spec_from_file_location("mg_lane", SCRIPTS / "merge-guard.py")
        mg = importlib.util.module_from_spec(spec); spec.loader.exec_module(mg)
        if budget is not None:
            mg.HOOK_BUDGET_S = budget
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp); (bindir / "gh").write_text(FAKE_GH); (bindir / "gh").chmod(0o755)
            (bindir / "fixture.json").write_text(json.dumps(fix))
            env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", FAKE_STATE=tmp, SECURITY_LANE_NOW=NOW, **env_over)
            return mg.security_lane_check("o", "r", 7, head, None, env)

    def test_a_fresh_passing_scan_allows(self):
        self.assertIsNone(self.guard(fixture()))

    def test_a_repo_without_the_lane_allows(self):
        self.assertIsNone(self.guard(fixture(contents={".github/workflows?ref=main": ENABLED[:1]})))

    def test_a_repo_with_no_workflows_directory_allows(self):
        # a 404 on .github/workflows means the lane is not enabled, not that it could not be evaluated
        self.assertIsNone(self.guard(fixture(contents={".github/workflows?ref=main": {"http": 404}})))

    def test_a_404_with_an_unreadable_root_still_blocks(self):
        # an unknown ref or a token without access also 404s the workflows listing; that is not "no workflows"
        msg = self.guard(fixture(contents={".github/workflows?ref=main": {"http": 404}, "?ref=main": {"http": 404}}))
        self.assertIn("security lane exited 2", msg)

    def test_a_repo_with_a_full_size_root_and_no_workflows_directory_allows(self):
        # the root probe only proves readability; the 1000-entry Contents cap must not turn it into a block
        big = [{"name": f"f{i}", "type": "file", "sha": "0" * 40} for i in range(1000)]
        self.assertIsNone(self.guard(fixture(contents={".github/workflows?ref=main": {"http": 404}, "?ref=main": big})))

    def test_other_errors_listing_workflows_still_block(self):
        self.assertIn("security lane exited 2", self.guard(fixture(contents={".github/workflows?ref=main": {"http": 502}})))

    def test_a_scan_gone_stale_since_ci_blocks(self):
        msg = self.guard(fixture(notes={8700: [note(policy="0" * 64)]}))
        self.assertIn("security lane exited 1", msg)
        self.assertIn("policy revision", msg)
        self.assertNotIn("::error::", msg)

    def test_a_moved_head_blocks(self):
        self.assertIn("security lane exited 2", self.guard(fixture(), head="e" * 40))

    def test_the_default_branch_comes_from_the_api(self):
        fix = fixture(); fix["default_branch"] = "trunk"  # main's listings no longer apply: "not enabled"
        self.assertIsNone(self.guard(fix))

    def test_an_unreadable_default_branch_blocks(self):
        msg = self.guard({**fixture(), "fail": {"pattern": r"^api repos/o/r$"}})
        self.assertIn("could not read the default branch of o/r", msg)

    def test_running_out_of_budget_blocks(self):
        msg = self.guard({**fixture(), "sleep": 0.3}, budget=0.2)
        self.assertIn("security lane did not finish within", msg)

    def test_a_merge_inside_actions_is_not_a_gate_run(self):
        """Check h is the gate's own: the guard strips GITHUB_ACTIONS and GITHUB_WORKFLOW_SHA from the lane."""
        self.assertIsNone(self.guard(fixture(contents=GateWorkflowFile.STALE), GITHUB_ACTIONS="true",
                                     GITHUB_WORKFLOW_SHA=GATE_RUN_SHA))

    def test_a_block_from_a_lane_unlike_the_repos_says_re_vendor(self):
        stale = {8700: [note(policy="0" * 64)]}
        fix = {**fixture(notes=stale), "scripts": {"check-security-scan.py": str(SCRIPTS / "merge-guard.py")}}
        msg = self.guard(fix)
        self.assertIn("re-vendor review-gate", msg)
        self.assertIn("security lane exited 1", msg)
        fix["scripts"] = {"check-security-scan.py": str(LANE)}
        msg = self.guard(fix)
        self.assertIn("security lane exited 1", msg)
        self.assertNotIn("re-vendor", msg)


if __name__ == "__main__":
    unittest.main()
