"""CS-VENDORED-BEHIND-BLOCKS steps 2-3: the doctor and the required Review Gate FAIL a vendored copy whose files
differ from upstream main, or installed copies that differ from the vendored skill.

Plan: plans/2026-12-02-review-gate-vendored-behind-blocks.md. Upstream is served by upstream_fixture.py (fake gh,
fake aec, no network); the repos are real git repos and the fix command is the one the doctor prints, run verbatim.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("upstream_fixture", HERE / "upstream_fixture.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

sys.path.insert(0, str(HERE))
import test_forged_gate  # noqa: E402  (its TestCases stay out of this module's namespace: not run twice)

SKILL = fx.SKILL
CHECKER = SKILL / "scripts" / "check-vendored-skill.py"  # what the gate loads from the default branch
TEMPLATE_DOCTOR_JOB = (SKILL / "templates" / "review-gate-doctor.yml").read_bytes()
DOCTOR_JOB = Path(".github") / "workflows" / "review-gate-doctor.yml"
VENDORED = Path(".claude") / "skills" / "review-gate"
CLONE_MAIN_JOB = """name: Review Gate Doctor
on: pull_request
jobs:
  doctor:
    runs-on: ubuntu-latest
    steps:
      - run: git clone --depth 1 https://github.com/bernierllc/claude-skills /tmp/cs && python3 /tmp/cs/review-gate/scripts/doctor-review-gate.py --strict
"""
FIX_MARK = "update, then commit: "


class VendoredBehind(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.up = fx.Upstream(self.tmp)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.up.env, capture_output=True, text=True,
                              check=True).stdout

    def behind(self, version=None, doctor_job=None):
        """Commit a vendored copy with older files (an extra file), stamped `version` (default: one below upstream)."""
        dest = fx.copy_skill(self.repo / VENDORED)
        fx.restamp(dest, version or "0.0.1")
        (dest / "scripts" / "dropped-in-a-later-release.py").write_text("# only the old copy has this\n")
        self.install(dest, *(["--doctor-job"] if doctor_job == "vendored" else []))
        if doctor_job == "clone-main":
            (self.repo / DOCTOR_JOB).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / DOCTOR_JOB).write_text(CLONE_MAIN_JOB)
        (self.repo / "README.md").write_text("app\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        return dest

    def current(self):
        dest = fx.copy_skill(self.repo / VENDORED)
        self.install(dest, "--doctor-job")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        return dest

    def install(self, skill_dir, *args):
        subprocess.run([sys.executable, str(skill_dir / "scripts" / "install-workflow.py"), *args], cwd=self.repo,
                       env=self.up.env, capture_output=True, check=True)

    def doctor(self, skill_dir=None, *args):
        """The vendored doctor by default: the doctor job runs the repo's committed copy (is_self)."""
        script = (skill_dir or self.repo / VENDORED) / "scripts" / "doctor-review-gate.py"
        return subprocess.run([sys.executable, str(script), *args], cwd=self.repo, env=self.up.env,
                              capture_output=True, text=True)

    def fix_command(self, proc):
        line = next((ln for ln in proc.stdout.splitlines() if FIX_MARK in ln), None)
        self.assertIsNotNone(line, proc.stdout)
        self.assertTrue(line.startswith(f"FAIL {VENDORED} is "), line)
        return line.split(FIX_MARK, 1)[1]

    def test_behind_then_the_printed_command_then_the_doctor_exits_0(self):
        for job in ("clone-main", "vendored", None):
            with self.subTest(doctor_job=job):
                self.setUp()
                self.behind(doctor_job=job)
                for args in ((), ("--strict",)):
                    proc = self.doctor(None, *args)
                    self.assertEqual(proc.returncode, 1, proc.stdout)
                cmd = self.fix_command(self.doctor())
                self.assertEqual(cmd, fx.SHARED.fix_command(self.up.version))
                run = subprocess.run(["bash", "-c", cmd], cwd=self.repo, env=self.up.env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                after = self.doctor(None, "--strict")
                self.assertEqual(after.returncode, 0, after.stdout)
                self.assertIn(f"OK vendored skill {VENDORED} {self.up.version} matches upstream {self.up.version}",
                              after.stdout)
                if job is None:  # 5.4.1: the doctor runs PR code on vars.CI_RUNNER; the fix never opts a repo into it
                    self.assertFalse((self.repo / DOCTOR_JOB).exists())
                else:
                    self.assertEqual((self.repo / DOCTOR_JOB).read_bytes(), TEMPLATE_DOCTOR_JOB)
                self.assertEqual(self.git("status", "--porcelain"), "")  # everything it wrote was committed
                self.assertNotIn("__pycache__", self.git("ls-files"))  # nor bytecode the scripts left behind
                self.assertEqual(self.git("log", "-1", "--format=%s").strip(),
                                 f"chore(review-gate): update vendored skill to {self.up.version}")
                self.assertEqual(fx.SHARED.tracked_digest(self.repo / VENDORED), fx.SHARED.dir_digest(self.up.skill))

    def test_a_clone_main_repo_with_no_vendored_copy_goes_red_at_publication_and_the_update_command_clears_it(self):
        """Program Cop ruling on #191: the clone-main doctor job runs upstream main's doctor --strict, so publishing
        a release whose review-gate.yml changed turns that non-required check red with a fix line; the update PR's
        command (the one every update PR runs) vendors the skill and the doctor passes."""
        self.install(self.up.skill)  # installed from an earlier release: its gate differs, no refresh workflow
        gate = self.repo / ".github" / "workflows" / "review-gate.yml"
        gate.write_text(gate.read_text() + "# an earlier release's gate\n")
        (self.repo / ".github" / "workflows" / "review-gate-refresh.yml").unlink(missing_ok=True)
        (self.repo / DOCTOR_JOB).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / DOCTOR_JOB).write_text(CLONE_MAIN_JOB)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.assertFalse((self.repo / VENDORED).exists())
        red = self.doctor(self.up.skill, "--strict")  # what the clone-main job runs, from upstream main
        self.assertEqual(red.returncode, 1, red.stdout)
        self.assertIn("FAIL .github/workflows/review-gate.yml differs from this skill's template; re-run "
                      "install-workflow.py --force", red.stdout)
        run = subprocess.run(["bash", "-c", fx.SHARED.fix_command(self.up.version)], cwd=self.repo, env=self.up.env,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        after = self.doctor(None, "--strict")  # now the vendored doctor job
        self.assertEqual(after.returncode, 0, after.stdout)
        self.assertEqual((self.repo / DOCTOR_JOB).read_bytes(), TEMPLATE_DOCTOR_JOB)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_the_command_commits_nothing_outside_what_it_wrote(self):
        self.behind(doctor_job="vendored")
        (self.repo / "README.md").write_text("an unrelated tracked edit\n")
        (self.repo / "scripts" / "untracked.py").write_text("# untracked\n")
        (self.repo / "scripts" / "staged.py").write_text("# staged\n")
        (self.repo / ".github" / "workflows" / "staged.yml").write_text("name: staged\n")
        self.git("add", "--", "scripts/staged.py", ".github/workflows/staged.yml")
        cmd = self.fix_command(self.doctor())
        run = subprocess.run(["bash", "-c", cmd], cwd=self.repo, env=self.up.env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        committed = set(self.git("show", "--name-only", "--format=", "HEAD").split())
        for path in ("README.md", "scripts/untracked.py", "scripts/staged.py", ".github/workflows/staged.yml"):
            self.assertNotIn(path, committed)
        status = self.git("status", "--porcelain").splitlines()
        self.assertEqual(sorted(status), sorted([" M README.md", "A  .github/workflows/staged.yml",
                                                 "A  scripts/staged.py", "?? scripts/untracked.py"]))

    def test_up_to_date_passes(self):
        self.current()
        proc = self.doctor(None, "--strict")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        proc = self.doctor(SKILL)  # the installed (aec) doctor agrees
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_a_version_bump_over_old_files_is_not_current(self):
        for stamp in (self.up.version, "99.0.0"):  # claims upstream's version, or one past it
            with self.subTest(stamp=stamp):
                self.setUp()
                self.behind(version=stamp)
                for skill_dir in (None, SKILL):
                    proc = self.doctor(skill_dir)
                    self.assertEqual(proc.returncode, 1, proc.stdout)
                    self.assertIn(f"FAIL {VENDORED} is {stamp}, upstream is {self.up.version} and its files differ",
                                  proc.stdout)

    def test_an_unreadable_upstream_is_never_current(self):
        cases = {"gh fails": lambda: self.up.unreadable(),
                 "malformed manifest": lambda: self.up.publish(raw="{not json"),
                 "bad digest": lambda: self.up.publish(digest="sha256:nothex"),
                 "no review-gate entry": lambda: self.up.publish(raw='{"skills": {}}')}
        for name, break_upstream in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.current()
                break_upstream()
                for skill_dir in (None, SKILL):
                    proc = self.doctor(skill_dir)
                    self.assertEqual(proc.returncode, 1, proc.stdout)
                    self.assertIn("UNVERIFIED upstream: ", proc.stdout)
                    self.assertNotIn("Traceback", proc.stderr)


class GateMode(VendoredBehind):
    """check-vendored-skill.py --repo --sha, as the Review Gate runs it: this (default-branch) code reads the PR
    head through the Git Data API (served from the temp repo's real objects) and never executes what it reads."""

    def gate(self, sha=None, repo="o/r", **env):
        sha = sha or self.git("rev-parse", "HEAD").strip()
        return subprocess.run([sys.executable, str(CHECKER), "--repo", repo, "--sha", sha], cwd=self.tmp,
                              env={**self.up.env, "FAKE_REPO": str(self.repo), **env}, capture_output=True, text=True)

    def commit(self, path, data, message="edit"):
        (self.repo / path).write_bytes(data)
        self.git("add", "--", str(path))
        self.git("commit", "-q", "-m", message)

    def assert_fails(self, proc, *needles):
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        for needle in needles:
            self.assertIn(needle, proc.stdout)

    def test_behind_fails_with_the_fix_and_the_update_pr_passes(self):
        self.behind(doctor_job="vendored")
        old = self.git("rev-parse", "HEAD").strip()
        self.assert_fails(self.gate(old), f"FAIL {VENDORED} does not match upstream review-gate {self.up.version}",
                          f"Fix: {fx.SHARED.fix_command(self.up.version)}")
        cmd = self.fix_command(self.doctor())
        run = subprocess.run(["bash", "-c", cmd], cwd=self.repo, env=self.up.env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        proc = self.gate()  # the head that brings the repo to upstream: no deadlock
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("OK vendored review-gate matches upstream", proc.stdout)

    def test_up_to_date_passes(self):
        self.current()
        self.commit(Path("README.md"), b"an unrelated change\n")  # an unrelated PR on a current repo
        proc = self.gate()
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_a_version_bump_over_old_files_fails(self):
        for stamp in (self.up.version, "99.0.0"):
            with self.subTest(stamp=stamp):
                self.setUp()
                self.behind(version=stamp)
                self.assert_fails(self.gate(), f"FAIL {VENDORED} does not match upstream")

    def test_installed_copies_must_be_the_vendored_skills_own(self):
        for path in (Path("scripts") / "check-review-gate.py", Path(".github") / "workflows" / "review-gate.yml",
                     Path("scripts") / "check-vendored-skill.py"):
            with self.subTest(path=str(path)):
                self.setUp()
                self.current()
                self.commit(path, (self.repo / path).read_bytes() + b"# altered\n")
                self.assert_fails(self.gate(), f"FAIL {path} differs from {VENDORED}/")
        with self.subTest("missing"):
            self.setUp()
            self.current()
            self.git("rm", "-q", "--", "scripts/check-review-gate.py")
            self.git("commit", "-q", "-m", "drop")
            self.assert_fails(self.gate(), "FAIL scripts/check-review-gate.py is missing")

    def test_the_documented_detector_exemption_passes(self):
        """The one exemption (Step 2.3): a newer or custom aec check-forged-gate-names.py that --force keeps."""
        self.current()
        detector = Path("scripts") / fx.SHARED.DETECTOR
        self.commit(detector, b"# newer aec copy\n" + (SKILL / "scripts" / fx.SHARED.DETECTOR).read_bytes())
        proc = self.gate()
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_head_content_is_data_never_run(self):
        """A head whose scripts (vendored and installed) would write a marker if run: the gate reads them as blobs
        and fails on the digest; the marker never appears."""
        self.current()
        marker = self.tmp / "ran"
        evil = f"open({str(marker)!r}, 'w').write('ran')\n".encode()
        for path in (VENDORED / "scripts" / "check-vendored-skill.py", Path("scripts") / "check-vendored-skill.py",
                     Path("scripts") / "check-review-gate.py", VENDORED / "SKILL.md"):
            (self.repo / path).write_bytes(evil)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "evil")
        self.assert_fails(self.gate(), f"FAIL {VENDORED} does not match upstream")
        self.assertFalse(marker.exists())

    def test_unreadable_upstream_or_head_is_never_current(self):
        self.current()
        self.up.unreadable()
        self.assert_fails(self.gate(), "UNVERIFIED upstream: ")
        self.up.publish()
        self.assert_fails(self.gate(FAKE_TRUNCATED="1"), "UNVERIFIED head: ", "truncated")
        self.assert_fails(self.gate("f" * 40), "UNVERIFIED head: ")  # a head the API cannot read

    def test_claude_skills_itself_compares_installed_copies_only(self):
        """Upstream is the source: no digest; its installed copies must equal its own review-gate/ files."""
        dest = fx.copy_skill(self.repo / "review-gate")
        self.install(dest)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.up.unreadable()  # never read for upstream itself
        proc = self.gate(repo="bernierllc/claude-skills")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.commit(Path("scripts") / "check-review-gate.py", b"# stale\n")
        self.assert_fails(self.gate(repo="bernierllc/claude-skills"),
                          "FAIL scripts/check-review-gate.py differs from review-gate/scripts/check-review-gate.py")


    def gitlink_repo(self):
        """agents-environment-config's layout: .claude/skills is a gitlink to claude-skills (no files under it in
        the head tree), the installed copies are ordinary files. Returns (upstream git dir, current pin)."""
        up = self.tmp / "claude-skills"
        fx.copy_skill(up / "review-gate")
        run = lambda *a: subprocess.run(["git", "-C", str(up), *a], env=self.up.env, capture_output=True,
                                        text=True, check=True).stdout.strip()
        run("init", "-q", "-b", "main")
        run("add", "-A")
        run("commit", "-q", "-m", "current")
        current = run("rev-parse", "HEAD")
        (up / "review-gate" / "SKILL.md").write_text("an older review-gate\n")
        run("commit", "-q", "-am", "older")
        self.older = run("rev-parse", "HEAD")
        self.install(up / "review-gate")
        self.git("add", "-A")  # before the gitlink: with nothing checked out at .claude/skills, add -A drops it
        self.git("update-index", "--add", "--cacheinfo", f"160000,{current},.claude/skills")
        self.git("commit", "-q", "-m", "init")
        return up, current

    def pin(self, commit):
        self.git("update-index", "--cacheinfo", f"160000,{commit},.claude/skills")
        self.git("commit", "-q", "-m", "move the submodule")

    def test_a_skill_vendored_through_a_submodule_is_read_from_the_pinned_commit(self):
        """aec #233 (Codex P1 r4807408028): .claude/skills is a gitlink, so the head tree has no files under it."""
        up, _ = self.gitlink_repo()
        ok = self.gate(FAKE_UPSTREAM_GIT=str(up))
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertIn("OK vendored review-gate matches upstream", ok.stdout)
        self.pin(self.older)  # a commit upstream serves, but not the published review-gate
        self.assert_fails(self.gate(FAKE_UPSTREAM_GIT=str(up)),
                          f"FAIL {VENDORED} (submodule .claude/skills@{self.older[:12]}) does not match upstream",
                          "Fix: move the submodule to bernierllc/claude-skills main")
        tree = subprocess.run(["git", "-C", str(up), "rev-parse", "main^^{tree}"], capture_output=True, text=True,
                              check=True).stdout.strip()
        self.pin(tree)  # the current commit's tree id: same content, but no submodule can check out a tree
        self.assert_fails(self.gate(FAKE_UPSTREAM_GIT=str(up)), "UNVERIFIED head: the submodule at .claude/skills "
                          f"pins {tree}, which bernierllc/claude-skills cannot serve", f"git/commits/{tree}")
        self.pin("e" * 40)  # a commit upstream cannot serve
        self.assert_fails(self.gate(FAKE_UPSTREAM_GIT=str(up)), "UNVERIFIED head: the submodule at .claude/skills "
                          f"pins {'e' * 40}, which bernierllc/claude-skills cannot serve")

    def test_a_submodule_pin_does_not_excuse_the_installed_copies(self):
        up, _ = self.gitlink_repo()
        self.commit(Path("scripts") / "check-review-gate.py", b"# stale\n")
        proc = self.gate(FAKE_UPSTREAM_GIT=str(up))
        self.assert_fails(proc,
                          f"FAIL scripts/check-review-gate.py differs from {VENDORED}/scripts/check-review-gate.py",
                          "git -C .claude/skills fetch https://github.com/bernierllc/claude-skills.git main",
                          "install-workflow.py --force --print-written) && git add -- .claude/skills $written")
        # 5.4.1: the doctor runs PR code on vars.CI_RUNNER, so the printed fix never opts a repo into it
        self.assertNotIn("--doctor-job", proc.stdout)

    def test_a_deleted_refresh_workflow_fails(self):
        """Without review-gate-refresh.yml a green gate outlives a release unnoticed, so it is an installed copy."""
        dest = fx.copy_skill(self.repo / "review-gate")
        self.install(dest)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.up.unreadable()
        self.git("rm", "-q", "--", ".github/workflows/review-gate-refresh.yml")
        self.git("commit", "-q", "-m", "drop the refresh")
        self.assert_fails(self.gate(repo="bernierllc/claude-skills"),
                          "FAIL .github/workflows/review-gate-refresh.yml is missing")

class MergeGuardVendored(GateMode):
    """3.3: merge-guard re-runs the check live before `gh pr merge`, so a release after the gate went green blocks
    the agent merge; a repo whose default branch has no check-vendored-skill.py yet is left to its own gate."""

    def guard(self, **env):
        spec = importlib.util.spec_from_file_location("mg_vendored", SKILL / "scripts" / "merge-guard.py")
        mg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mg)
        head = self.git("rev-parse", "HEAD").strip()
        return mg.vendored_skill_check("o", "r", head, None, {**self.up.env, "FAKE_REPO": str(self.repo), **env})

    def test_current_passes_and_a_later_release_blocks(self):
        self.current()
        self.assertIsNone(self.guard())
        self.up.publish(version="99.0.0", digest="sha256:" + "0" * 64)  # upstream released after the gate ran
        msg = self.guard()
        self.assertIn("vendored-skill check exited 1", msg)
        self.assertIn(f"- FAIL {VENDORED} does not match upstream review-gate 99.0.0", msg)
        self.assertIn(f"Fix: {fx.SHARED.fix_command('99.0.0')}", msg)

    def test_unreadable_upstream_blocks(self):
        self.current()
        self.up.unreadable()
        self.assertIn("UNVERIFIED upstream", self.guard())

    def test_a_repo_not_yet_on_the_enforcement_release_is_skipped(self):
        self.current()
        self.git("rm", "-q", "--", "scripts/check-vendored-skill.py")
        self.git("commit", "-q", "-m", "an old install")
        self.up.publish(version="99.0.0", digest="sha256:" + "0" * 64)
        self.assertIsNone(self.guard())

    def test_an_unreadable_default_branch_blocks(self):
        self.current()
        self.assertIn("could not tell whether o/r enforces", self.guard(FAKE_PROBE_ERROR="1"))


class GateWiring(unittest.TestCase):
    """The real review-gate.yml block runs the default branch's check-vendored-skill.py on the PR head and folds
    its result into the required check (the fake default branch serves a stub; GateMode tests the script)."""
    gate = test_forged_gate.ForgedGateWorkflow.gate

    def test_it_runs_from_the_default_branch_on_the_head(self):
        rc, out = self.gate([])
        self.assertEqual(rc, 0, out)
        self.assertIn("OK vendored --repo o/r --sha " + "a" * 40, out)
        loads = [c for c in self.calls if "contents/scripts/check-vendored-skill.py" in c]
        self.assertEqual(len(loads), 1, self.calls)
        self.assertIn("ref=main", loads[0])

    def test_a_failure_fails_the_gate_and_shows_the_fix(self):
        line = "FAIL .claude/skills/review-gate does not match upstream review-gate 9.9.9. Fix: aec update"
        with mock.patch.dict(os.environ, FAKE_VENDORED_RC="1", FAKE_VENDORED_OUT=line):
            rc, out = self.gate([])
        self.assertEqual(rc, 1, out)
        self.assertIn(line, out)

    def test_a_missing_script_fails_closed(self):
        rc, out = self.gate([], missing=("check-vendored-skill.py",))
        self.assertEqual(rc, 1, out)
        self.assertIn("Could not load trusted scripts/check-vendored-skill.py from default branch main", out)



class GateRefresh(unittest.TestCase):
    """refresh-review-gate.py's decisions per open PR; the re-run, nudge and listing helpers it reuses are the
    Security Refresh's, tested in test_security_lane.py. Stubs record what it asked for."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("refresh_review_gate", SKILL / "scripts" / "refresh-review-gate.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.calls = []

    def run_refresh(self, pulls, runs, results, token="", nudge=None):
        """pulls: [(number, draft)]; runs: {pr: (status, conclusion) or None}; results: {pr: check_head lines}."""
        calls = self.calls

        class Ambiguous(Exception):
            pass

        w = mock.Mock(Ambiguous=Ambiguous, _text=lambda pull, *keys: pull["head"]["sha"])
        scan = mock.Mock()
        scan._pages.return_value = [{"number": n, "draft": d, "head": {"sha": f"{n:040d}"}} for n, d in pulls]
        scan._gate_run.side_effect = lambda w_, repo, pr, head: (
            None if runs.get(pr) is None else {"id": 1, "status": runs[pr][0], "conclusion": runs[pr][1]})
        scan._rerun.side_effect = lambda *a: calls.append(("rerun", a[2]))
        scan._nudge.side_effect = lambda repo, pr, tok: calls.append(("nudge", pr, tok)) or (nudge or {}).get(pr)
        vendored = mock.Mock(Unverified=type("Unverified", (Exception,), {}))
        vendored.check_head.side_effect = lambda repo, head: results.get(str(int(head)), [])
        with mock.patch("sys.stdout"), mock.patch("sys.stderr") as err:
            rc = self.mod.refresh(w, scan, vendored, "o/r", token)
        return rc, "".join(c.args[0] for c in err.write.call_args_list)

    BEHIND = ["FAIL .claude/skills/review-gate does not match upstream review-gate 5.1.0. Fix: aec update"]

    def test_with_the_app_token_a_green_gate_now_behind_is_nudged_never_rerun(self):
        # a re-run replays the run's own (possibly pre-check) workflow; the label event runs the current one
        rc, _ = self.run_refresh([(7, False), (8, False)], {"7": ("completed", "success"), "8": ("completed", "success")},
                                 {"7": self.BEHIND, "8": self.BEHIND}, token="tok")
        self.assertEqual((rc, self.calls), (0, [("nudge", "7", "tok"), ("nudge", "8", "tok")]))

    def test_without_the_app_token_nothing_is_rerun_and_the_job_fails_naming_pr_and_secrets(self):
        # no run field identifies the review-gate.yml a re-run would replay, so there is no safe re-run path
        rc, err = self.run_refresh([(7, False)], {"7": ("completed", "success")}, {"7": self.BEHIND})
        self.assertEqual((rc, self.calls), (1, []))
        self.assertIn("PR #7: no App token", err)
        self.assertIn("GATE_REFRESH_APP_ID", err)

    def test_current_red_running_draft_and_runless_prs_are_left_alone(self):
        pulls = [(1, False), (2, False), (3, False), (4, True), (5, False)]
        runs = {"1": ("completed", "success"), "2": ("completed", "failure"), "3": ("in_progress", None),
                "4": ("completed", "success")}
        rc, _ = self.run_refresh(pulls, runs, {"2": self.BEHIND, "3": self.BEHIND, "4": self.BEHIND})
        self.assertEqual((rc, self.calls), (0, []))

    def test_a_failed_nudge_fails_and_names_the_pr(self):
        rc, err = self.run_refresh([(7, False)], {"7": ("completed", "success")}, {"7": self.BEHIND}, token="tok",
                                   nudge={"7": "could not toggle review:refresh (HTTP 403)"})
        self.assertEqual((rc, self.calls), (1, [("nudge", "7", "tok")]))
        self.assertIn("PR #7: could not toggle review:refresh (HTTP 403)", err)

    def test_an_unverified_result_reruns_nothing_and_fails(self):
        rc, err = self.run_refresh([(7, False)], {"7": ("completed", "success")},
                                   {"7": ["UNVERIFIED upstream: HTTP 502. Re-run the check"]})
        self.assertEqual((rc, self.calls), (1, []))
        self.assertIn("PR #7: could not verify its vendored skill (UNVERIFIED upstream", err)


class GateRefreshWorkflow(unittest.TestCase):
    """The real review-gate-refresh.yml: schedule only, least privilege, and it loads every script the refresh needs."""
    DOC = None

    def setUp(self):
        import yaml
        self.doc = yaml.safe_load((SKILL / "templates" / "review-gate-refresh.yml").read_text())
        self.job = self.doc["jobs"]["refresh"]

    def test_schedule_only_and_least_privilege(self):
        self.assertEqual(list(self.doc[True]), ["schedule"])  # YAML 1.1 reads `on` as True; no PR-controlled trigger
        self.assertEqual(self.doc["permissions"], {})
        # never re-runs (no actions: write); actions: read lists the gate runs, which a private repo refuses without it
        self.assertEqual(self.job["permissions"], {"actions": "read", "contents": "read", "pull-requests": "read"})
        mint = next(st for st in self.job["steps"] if st.get("id") == "app")
        self.assertRegex(mint["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")
        self.assertEqual(mint["with"]["permission-pull-requests"], "write")
        for step in self.job["steps"]:
            self.assertNotIn("${{", step.get("run", ""))

    def test_it_loads_the_refresh_script_and_every_helper_that_script_loads(self):
        import re
        run = next(st for st in self.job["steps"] if "run" in st)["run"]
        loaded = set(re.search(r"for name in ([^;]+);", run).group(1).split())
        script = (SKILL / "scripts" / "refresh-review-gate.py").read_text()
        needed = {"refresh-review-gate.py", *re.findall(r'_load\("\w+", "([\w.-]+)"\)', script)}
        self.assertEqual(loaded, needed)
        self.assertIn('python3 -I /tmp/refresh-review-gate.py', run)


if __name__ == "__main__":
    unittest.main()
