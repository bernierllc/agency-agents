"""install-workflow.py must not downgrade a repo's vendored aec detector.

Row: https://app.notion.com/p/41a4efecc95a81388f71da096a699f71 (origin: nevar-integrations PR #11).
"""
import importlib.util
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
# Only the claude-skills repo has its mirrors (scripts/, .github/) and this manifest beside the skill; an
# installed skill directory (e.g. nevar-fund's) has neither, so tests that need that layout skip there.
IN_CLAUDE_SKILLS = (SKILL.parent / "skills-manifest.json").is_file()
NOT_CLAUDE_SKILLS = "needs the claude-skills repo layout (skills-manifest.json beside the skill)"
INSTALLER = SKILL / "scripts" / "install-workflow.py"
_spec = importlib.util.spec_from_file_location("upstream_fixture", Path(__file__).with_name("upstream_fixture.py"))
upstream_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(upstream_fixture)


def upstream_env(test):
    """An env whose gh serves a manifest naming this skill's version and digest (upstream_fixture.py)."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    env = upstream_fixture.Upstream(tmp.name).env
    env.pop("GH_TOKEN", None)
    return env


def install(repo, *args):
    return subprocess.run([sys.executable, str(INSTALLER), *args], cwd=repo, capture_output=True, text=True)


DETECTOR = (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes()
SIGNATURE = b"def forged(check_runs, run_lookup, protected=None):"
assert SIGNATURE in DETECTOR
# a newer/custom detector the bundled wrapper runs against
COMPATIBLE = b"# newer aec copy\n" + DETECTOR
# #105 Codex P2: these define every name the wrapper uses, yet the wrapper cannot run against them
INCOMPATIBLE = DETECTOR.replace(SIGNATURE, b"def forged(check_runs, run_lookup):")  # old 2-arg forged
NO_JOB_RUN_ID = DETECTOR.replace(b"def job_run_id(check_run):", b"def run_id_of(check_run):")  # the lane calls job_run_id
assert NO_JOB_RUN_ID != DETECTOR
INCOMPATIBLE_VARIANTS = (
    INCOMPATIBLE,
    b"# custom\nPROTECTED = {}\ndef forged(c, l, protected=None): return []\n"
    b"def _gh_run_lookup(repo): return None\ndef _load_check_runs(text): return []\n",  # no Review Gate entry
    b"# old custom detector\nPROTECTED = {}\ndef forged(c, l): return []\n",
    b"def broken(:\n",
    b"x = " + b"1 + " * 100000 + b"1\n",  # claude-sonnet on 260ef36: ast.parse raised RecursionError
    DETECTOR.replace(SIGNATURE, b"def forged(check_runs, run_lookup, protected=None, *, audit):"),  # required kw-only
    NO_JOB_RUN_ID,
)


class VendoredDetector(unittest.TestCase):
    def test_incompatible_custom_detector_refuses_without_force(self):
        # 3.2.8 P2: a KEPT detector the upgraded wrapper cannot use would fail every gate run
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            for variant in INCOMPATIBLE_VARIANTS:
                with self.subTest(variant=variant[:40]):
                    dest.write_bytes(variant)
                    proc = install(repo)
                    self.assertEqual(proc.returncode, 1, proc.stderr)
                    self.assertIn("cannot run against", proc.stderr)
                    self.assertEqual(dest.read_bytes(), variant)
                    self.assertFalse((Path(repo) / "scripts" / "check-forged-review-gate.py").exists())
                    self.assertFalse((Path(repo) / ".github").exists())

    def test_the_installer_never_executes_the_repo_detector(self):
        # #105 Codex P1: compatibility is decided by parsing; repo code never runs on install
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as side:
            marker = Path(side) / "ran"
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            for body in (b"open(%r, 'w').close()\nraise SystemExit(0)\n" % str(marker).encode(),
                         COMPATIBLE + b"\nopen(%r, 'w').close()\n" % str(marker).encode()):
                with self.subTest(body=body[:30]):
                    dest.write_bytes(body)
                    install(repo)
                    install(repo, "--force")
                    self.assertFalse(marker.exists())

    def test_incompatible_custom_detector_is_backed_up_and_replaced_with_force(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            for variant in (INCOMPATIBLE, NO_JOB_RUN_ID):  # #145 Codex P1: a kept detector without job_run_id breaks the lane
                with self.subTest(variant=variant[:40]):
                    for bak in dest.parent.glob("*.bak"):
                        bak.unlink()
                    dest.write_bytes(variant)
                    proc = install(repo, "--force")
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(dest.read_bytes(), (SKILL / "scripts" / dest.name).read_bytes())
                    self.assertEqual(dest.with_name(dest.name + ".custom.bak").read_bytes(), variant)
                    self.assertIn("REPLACED", proc.stderr)

    def test_a_second_forced_replacement_keeps_the_first_backup(self):
        # #105 Codex P2: the first custom copy must survive a later forced upgrade of a second one
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            first, second = INCOMPATIBLE_VARIANTS[1], INCOMPATIBLE_VARIANTS[2]
            dest.write_bytes(first)
            self.assertEqual(install(repo, "--force").returncode, 0)
            dest.write_bytes(second)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.with_name(dest.name + ".custom.bak").read_bytes(), first)
            self.assertEqual(dest.with_name(dest.name + ".custom.1.bak").read_bytes(), second)

    def test_differing_repo_detector_is_left_untouched_even_with_force(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            dest.write_bytes(COMPATIBLE)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.read_bytes(), COMPATIBLE)
            self.assertIn("KEPT", proc.stderr)
            # everything else is still (re)installed
            self.assertEqual((Path(repo) / "scripts" / "check-forged-review-gate.py").read_bytes(),
                             (SKILL / "scripts" / "check-forged-review-gate.py").read_bytes())

    def test_the_3_2_19_pinless_detector_is_replaced_with_force(self):
        # 3.2.20: its map had set() for the main-via-staging guard job, so the job rejected its own run; a repo
        # vendored from 3.2.4-3.2.19 must be upgraded by --force, not KEPT as a "newer or custom" copy.
        old = subprocess.run(["git", "show", "0d3a553:review-gate/scripts/check-forged-gate-names.py"],
                             cwd=SKILL, capture_output=True)
        if old.returncode:
            self.skipTest("no git history (vendored layout)")
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            dest.write_bytes(old.stdout)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.read_bytes(), (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes())
            self.assertNotIn("KEPT", proc.stdout)

    def test_the_3_6_0_detector_without_notion_sync_is_replaced_with_force(self):
        # repos vendored from 3.2.20-3.6.0 must get the current map, not KEEP the old one.
        old = subprocess.run(["git", "show", "8b4b267:review-gate/scripts/check-forged-gate-names.py"],
                             cwd=SKILL, capture_output=True)
        if old.returncode:
            self.skipTest("no git history (vendored layout)")
        self.assertNotIn(b"Notion Sync", old.stdout)
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            dest.write_bytes(old.stdout)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.read_bytes(), (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes())
            self.assertNotIn("KEPT", proc.stderr)

    def test_known_older_vendored_detector_is_replaced_with_force(self):
        # #87 Codex P1: the 3.2.1-bundled detector (aec 46580fa) must be upgraded, not KEPT.
        import importlib.util
        spec = importlib.util.spec_from_file_location("iw", INSTALLER)
        iw = importlib.util.module_from_spec(spec); spec.loader.exec_module(iw)
        old = subprocess.run(["git", "show", "f599564b:review-gate/scripts/check-forged-gate-names.py"],
                             cwd=SKILL, capture_output=True)
        if old.returncode:
            self.skipTest("no git history (vendored layout)")
        import hashlib
        self.assertIn(hashlib.sha256(old.stdout).hexdigest(), iw.KNOWN_OLD)
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            dest.write_bytes(old.stdout)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.read_bytes(), (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes())
            self.assertNotIn("KEPT", proc.stderr)

    def test_the_3_7_0_detector_with_the_repo_specific_pin_is_replaced_with_force(self):
        # 3.10.1: the shared map no longer pins a repo-specific name; 3.7.0-3.9.7 copies are known older, not KEPT.
        old = subprocess.run(["git", "show", "c42f5d0:review-gate/scripts/check-forged-gate-names.py"],
                             cwd=SKILL, capture_output=True)
        if old.returncode:
            self.skipTest("no git history (vendored layout)")
        self.assertIn(b"Notion Sync", old.stdout)
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            dest.parent.mkdir()
            dest.write_bytes(old.stdout)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(dest.read_bytes(), (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes())
            self.assertNotIn("KEPT", proc.stderr)

    def test_byte_identical_detector_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            dest = Path(repo) / "scripts" / "check-forged-gate-names.py"
            before = dest.stat().st_mtime_ns
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("unchanged: " + str(dest.resolve()), proc.stdout)
            self.assertEqual(dest.stat().st_mtime_ns, before)

    def test_fresh_repo_gets_the_skill_copy(self):
        with tempfile.TemporaryDirectory() as repo:
            proc = install(repo)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((Path(repo) / "scripts" / "check-forged-gate-names.py").read_bytes(),
                             (SKILL / "scripts" / "check-forged-gate-names.py").read_bytes())
            self.assertNotIn("KEPT", proc.stderr)

    def test_install_reminds_who_must_vet_ci_runner(self):
        # 5.4.0: the gate and refresh jobs hold credentials and read vars.CI_RUNNER, so every (re-)vendor says so
        with tempfile.TemporaryDirectory() as repo:
            proc = install(repo)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = " ".join(proc.stdout.split())
            for part in ("vars.CI_RUNNER", "ephemeral one-job-per-VM runner", "never runs pull-request code",
                         "a Linux runner", "GATE_REFRESH_APP_*",
                         "review-gate-doctor.yml installed needs the ephemeral"):
                self.assertIn(part, out)

    def test_linter_is_vendored_and_runs_beside_the_checker(self):
        with tempfile.TemporaryDirectory() as repo:
            proc = install(repo)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            linter = Path(repo) / "scripts" / "lint-review-body.py"
            self.assertEqual(linter.read_bytes(), (SKILL / "scripts" / "lint-review-body.py").read_bytes())
            bad = subprocess.run([sys.executable, str(linter)], input="## Review\n\n- x\n", capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1, bad.stderr)
            self.assertIn("PR body line 3:", bad.stderr)

    @unittest.skipUnless(IN_CLAUDE_SKILLS, NOT_CLAUDE_SKILLS)
    def test_this_repo_mirrors_are_byte_identical(self):
        # claude-skills runs its own gate from scripts/ and .github/workflows/; they must equal the skill's copies.
        root = SKILL.parent
        for name in installer().VENDORED_SCRIPTS:
            self.assertEqual((root / "scripts" / name).read_bytes(), (SKILL / "scripts" / name).read_bytes(), name)
        for linter in (root / "scripts" / "lint-review-body.py", SKILL / "scripts" / "lint-review-body.py"):
            self.assertTrue(os.access(linter, os.X_OK), linter)
        self.assertEqual((root / ".github" / "workflows" / "review-gate.yml").read_bytes(),
                         (SKILL / "templates" / "review-gate.yml").read_bytes())


DOCTOR = SKILL / "scripts" / "doctor-review-gate.py"


def doctor_script_lines(repo, env=None, *args):
    proc = subprocess.run([sys.executable, str(DOCTOR), *args], cwd=repo, capture_output=True, text=True, env=env)
    return proc, [line for line in proc.stdout.splitlines() if " scripts/" in line and "workflows" not in line]


class DoctorVendoredDrift(unittest.TestCase):
    """doctor-review-gate.py compares every vendored script with the skill's copy (3.2.12)."""

    def test_fresh_install_reports_every_vendored_script_ok(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            proc, lines = doctor_script_lines(repo)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(lines, [f"OK vendored script scripts/{n}" for n in installer().VENDORED_SCRIPTS])

    def test_without_gh_the_local_checks_run_and_doctor_warns(self):
        # 3.2.13: a machine without the GitHub CLI used to crash with FileNotFoundError after the local checks
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as empty_path:
            install(repo)
            proc, lines = doctor_script_lines(repo, env={**os.environ, "PATH": empty_path})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertIn("WARN gh (GitHub CLI) not found; skip label and ruleset checks", proc.stdout)
            self.assertEqual(lines, [f"OK vendored script scripts/{n}" for n in installer().VENDORED_SCRIPTS])

    @unittest.skipUnless(IN_CLAUDE_SKILLS, NOT_CLAUDE_SKILLS + " and its git history")
    def test_an_old_checker_and_a_missing_linter_fail(self):
        old = subprocess.run(["git", "show", "bce2e9c0:review-gate/scripts/check-review-gate.py"],
                             cwd=SKILL, capture_output=True, check=True).stdout  # review-gate 3.2.10
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            (Path(repo) / "scripts" / "check-review-gate.py").write_bytes(old)
            (Path(repo) / "scripts" / "lint-review-body.py").unlink()
            proc, lines = doctor_script_lines(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout)  # CS-VENDORED-BEHIND-BLOCKS: block, don't warn
            self.assertIn("FAIL scripts/check-review-gate.py differs from the skill; re-run "
                          "install-workflow.py --force and merge it to the default branch", lines)
            self.assertIn("FAIL missing scripts/lint-review-body.py; re-run install-workflow.py and merge it "
                          "to the default branch", lines)
            self.assertIn("FAIL 2 gate file(s) above differ from the skill; the gate runs those copies", proc.stdout)
            self.assertIn("OK vendored script scripts/check-forged-review-gate.py", lines)
            # one line per vendored script, taken from the installer's own list
            self.assertEqual(len(lines), len(installer().VENDORED_SCRIPTS), lines)


class InstalledSkillLayout(unittest.TestCase):
    """The skill's tests also run from an installed skill directory, without the claude-skills tree."""

    @unittest.skipUnless(IN_CLAUDE_SKILLS, "already running from an installed skill directory")
    def test_module_skips_repo_layout_tests_outside_claude_skills(self):
        with tempfile.TemporaryDirectory() as d:
            skill = Path(d) / "skills" / "review-gate"
            shutil.copytree(SKILL, skill, ignore=shutil.ignore_patterns("__pycache__"))
            proc = subprocess.run([sys.executable, "-m", "unittest", "-v", "test_install_workflow"],
                                  cwd=skill / "tests", capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertRegex(proc.stderr, r"test_this_repo_mirrors_are_byte_identical .*skipped 'needs the claude-skills")
            self.assertNotIn("FileNotFoundError", proc.stderr)


def installer():
    spec = importlib.util.spec_from_file_location("install_workflow", INSTALLER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod



class DoctorStrict(unittest.TestCase):
    """A differing gate file fails with or without --strict (5.0.0; --strict failed it alone in 3.2.14-4.x)."""

    def no_gh(self):
        self._path = tempfile.TemporaryDirectory()
        self.addCleanup(self._path.cleanup)
        return {**os.environ, "PATH": self._path.name}  # local checks only, as in CI without a token

    def test_checker_vendored_without_closer_permissions_fails(self):
        src = (SKILL / "scripts" / "check-review-gate.py").read_text()
        start = src.index("def closer_permissions(")
        stale = src[:start] + src[src.index("\ndef ", start + 1) + 1:]  # an old copy without the function
        self.assertNotIn("def closer_permissions(", stale)
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            (Path(repo) / "scripts" / "check-review-gate.py").write_text(stale)
            default, _ = doctor_script_lines(repo, self.no_gh())
            strict, lines = doctor_script_lines(repo, self.no_gh(), "--strict")
            self.assertEqual(default.returncode, 1, default.stdout)
            self.assertEqual(strict.returncode, 1, strict.stdout)
            self.assertIn("FAIL scripts/check-review-gate.py differs from the skill; re-run "
                          "install-workflow.py --force and merge it to the default branch", lines)
            self.assertIn("FAIL 1 gate file(s) above differ from the skill; the gate runs those copies", strict.stdout)

    def test_fresh_install_passes_strict(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh(), "--strict")
            self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_missing_workflow_and_script_fail(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            (Path(repo) / ".github" / "workflows" / "review-gate.yml").unlink()
            (Path(repo) / "scripts" / "lint-review-body.py").unlink()
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("FAIL missing .github/workflows/review-gate.yml", proc.stdout)
            self.assertIn("FAIL 2 gate file(s) above differ from the skill; the gate runs those copies", proc.stdout)

    def test_a_kept_newer_aec_detector_passes_strict(self):
        # the installer keeps it, so --strict must not fail a repo for what --force would not change
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            (Path(repo) / "scripts" / "check-forged-gate-names.py").write_bytes(COMPATIBLE)
            proc, lines = doctor_script_lines(repo, self.no_gh(), "--strict")
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("WARN scripts/check-forged-gate-names.py differs from the skill; the installer keeps it as a "
                          "newer or custom agents-environment-config copy", lines)
            default, _ = doctor_script_lines(repo, self.no_gh())
            self.assertEqual(default.returncode, 0, default.stdout)  # the one WARN exemption: not a FAIL either way


class SecurityRefreshInstall(unittest.TestCase):
    """Security Refresh is installed only beside nevar-security-review's scan workflow, byte-identical."""

    def test_only_with_the_scan_workflow(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = Path(repo) / ".github" / "workflows" / "review-gate-security-refresh.yml"
            install(repo)
            self.assertFalse(dest.exists())
            (Path(repo) / ".github" / "workflows" / "review-gate-security-scan.yml").write_text("name: Security Scan\n")
            install(repo)
            self.assertEqual(dest.read_bytes(), (SKILL / "templates" / "review-gate-security-refresh.yml").read_bytes())

    def test_doctor_warns_strict_when_the_scan_has_no_refresh(self):
        scan_template = SKILL.parent / "nevar-security-review" / "templates" / "review-gate-security-scan.yml"
        if not scan_template.is_file():  # the doctor compares the scan workflow with this sibling skill's template
            self.skipTest("nevar-security-review is not installed beside review-gate")
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as empty_path:
            install(repo)
            (Path(repo) / ".github" / "workflows" / "review-gate-security-scan.yml").write_bytes(scan_template.read_bytes())
            proc, _ = doctor_script_lines(repo, {**os.environ, "PATH": empty_path}, "--strict")
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("WARN .github/workflows/review-gate-security-refresh.yml is missing", proc.stdout)
            install(repo)
            proc, _ = doctor_script_lines(repo, {**os.environ, "PATH": empty_path}, "--strict")
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("OK workflow .github/workflows/review-gate-security-refresh.yml", proc.stdout)


class DoctorJob(unittest.TestCase):
    """3.2.19: --doctor-job writes a no-clone job that runs the repo's own vendored doctor --strict."""

    def test_written_only_on_request(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            self.assertFalse((Path(repo) / ".github" / "workflows" / "review-gate-doctor.yml").exists())
            install(repo, "--doctor-job")
            written = (Path(repo) / ".github" / "workflows" / "review-gate-doctor.yml").read_bytes()
            self.assertEqual(written, (SKILL / "templates" / "review-gate-doctor.yml").read_bytes())

    def test_an_installed_doctor_is_refreshed_without_the_flag(self):
        """5.4.1: the printed fix command carries no --doctor-job, so a repo that opted in must still get the new file."""
        with tempfile.TemporaryDirectory() as repo:
            doctor = Path(repo) / ".github" / "workflows" / "review-gate-doctor.yml"
            install(repo, "--doctor-job")
            doctor.write_text("# stale\n")
            install(repo, "--force")
            self.assertEqual(doctor.read_bytes(), (SKILL / "templates" / "review-gate-doctor.yml").read_bytes())

    def test_job_clones_nothing_and_runs_the_vendored_doctor_strict(self):
        import yaml
        text = (SKILL / "templates" / "review-gate-doctor.yml").read_text()
        self.assertNotIn("git clone", text)  # 3.2.18 cloned claude-skills main at run time
        self.assertNotIn("github.com/", text)
        wf = yaml.safe_load(text)
        self.assertEqual(wf[True], "pull_request")  # YAML 1.1 reads the `on` key as True
        self.assertEqual(wf["permissions"], {"contents": "read"})
        steps = wf["jobs"]["doctor"]["steps"]
        self.assertRegex(steps[0]["uses"], r"^actions/checkout@[0-9a-f]{40}$")  # pinned: the job runs PR-head Python
        self.assertIn("# Trust boundary:", text)
        self.assertIn("Never add a secret, a write permission or a required-check status here.", text)
        self.assertEqual(steps[0]["with"], {"persist-credentials": False})
        run = steps[1]["run"]
        self.assertIn("python3 .claude/skills/review-gate/scripts/doctor-review-gate.py --strict", run)
        self.assertNotIn("${{", run)  # nothing from the event is interpolated into the shell

    def run_step(self, repo):
        import yaml
        run = yaml.safe_load((SKILL / "templates" / "review-gate-doctor.yml").read_text())["jobs"]["doctor"]["steps"][1]["run"]
        return subprocess.run(["bash", "-c", run], cwd=repo, capture_output=True, text=True, env=upstream_env(self))

    def test_step_passes_in_a_repo_with_a_current_vendored_skill(self):
        with tempfile.TemporaryDirectory() as repo:
            vendor(repo)
            install(repo)
            proc = self.run_step(repo)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_step_fails_closed_naming_the_fix_without_a_vendored_skill(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            proc = self.run_step(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("::error::", proc.stdout)
            self.assertIn("aec install skill review-gate", proc.stdout)


def skill_version(skill_dir):
    for line in (Path(skill_dir) / "SKILL.md").read_text().splitlines()[1:]:
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError("no version")


def one_release_behind(version):
    major, minor, patch = (int(x) for x in version.split("."))
    if patch:
        return f"{major}.{minor}.{patch - 1}"
    return f"{major}.{minor - 1}.999" if minor else f"{major - 1}.999.999"  # x.y.0 has no patch below it


def vendor(repo, version=None):
    """Track a copy of this skill at .claude/skills/review-gate, optionally stamped with an older version."""
    dest = Path(repo) / ".claude" / "skills" / "review-gate"
    shutil.copytree(SKILL, dest, ignore=shutil.ignore_patterns(".*", "__pycache__"))
    if version:
        current = skill_version(SKILL)
        for name in ("SKILL.md", "hooks.json"):
            f = dest / name
            f.write_text(f.read_text().replace(current, version, 1))
        (dest / "scripts" / "dropped-in-a-later-release.py").write_text("# only the old copy has this\n")
    return dest


# Runs the real installer with --force and a fault at the swap: just before the staged copy is renamed
# into place, either SIGKILL the process or make .claude/skills read-only (so that rename and the
# rename back both fail). An audit hook is the fault point; no installer code is replaced.
SWAP_FAULT = """
import os, runpy, signal, sys
installer, action, parent = sys.argv[1:4]
def hook(event, args):
    if event == "os.rename" and ".new-" in os.fsdecode(args[0]):
        if action == "kill":
            os.kill(os.getpid(), signal.SIGKILL)
        os.chmod(parent, 0o555)
sys.addaudithook(hook)
sys.argv = [installer, "--force"]
runpy.run_path(installer, run_name="__main__")
"""


def install_at_swap(repo, action):
    parent = Path(repo) / ".claude" / "skills"
    return subprocess.run([sys.executable, "-c", SWAP_FAULT, str(INSTALLER), action, str(parent)],
                          cwd=repo, capture_output=True, text=True)


# Runs the real installer with the fd walk reported unavailable (as on native Windows), so `_first_symlink` takes
# the lstat walk. Only the capability helper is replaced; every other line of the installer runs as shipped.
LSTAT_RUNNER = """
import importlib.util, sys
installer, *args = sys.argv[1:]
spec = importlib.util.spec_from_file_location("install_workflow", installer)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod._fd_walk_supported = lambda: False
sys.argv = [installer, *args]
sys.exit(mod.main())
"""


# LSTAT_RUNNER plus Windows junction metadata: lstat of the repo-relative path in argv[2] reports a directory with
# FILE_ATTRIBUTE_REPARSE_POINT set and S_ISLNK false. Only the OS boundary is faked; the installer runs as shipped.
REPARSE_RUNNER = """
import importlib.util, os, stat, sys, types
installer, junction, *args = sys.argv[1:]
spec = importlib.util.spec_from_file_location("install_workflow", installer)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod._fd_walk_supported = lambda: False
target, real = os.path.join(os.getcwd(), junction), os.lstat
def lstat(path, *a, **k):
    st = real(path, *a, **k)
    if os.fspath(path) == target:
        return types.SimpleNamespace(st_mode=st.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return st
os.lstat = lstat
sys.argv = [installer, *args]
sys.exit(mod.main())
"""


def tree(d):
    d = Path(d)
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and not any(x.startswith(".") for x in p.relative_to(d).parts)}


class VendoredSkillRefresh(unittest.TestCase):
    """3.2.19: the tracked .claude/skills/review-gate is refreshed as ONE unit, never file by file."""

    def test_force_replaces_a_copy_one_release_behind_as_a_whole(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
            self.assertTrue((dest / "scripts" / "dropped-in-a-later-release.py").is_file())
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(tree(dest), tree(SKILL))  # stale-only file gone, every file current
            old, new = one_release_behind(skill_version(SKILL)), skill_version(SKILL)
            self.assertIn(f".claude/skills/review-gate ({old} -> {new}); commit the whole directory", proc.stdout)

    def test_without_force_a_stale_copy_is_left_whole_and_named(self):
        with tempfile.TemporaryDirectory() as repo:
            old = one_release_behind(skill_version(SKILL))
            dest = vendor(repo, old)
            before = tree(dest)
            proc = install(repo)
            self.assertEqual(tree(dest), before)
            self.assertIn(f".claude/skills/review-gate is {old}", proc.stdout)
            self.assertIn("--force", proc.stdout)

    def test_a_current_or_newer_copy_is_never_touched(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo, "99.0.0")
            before = tree(dest)
            install(repo, "--force")
            self.assertEqual(tree(dest), before)

    def test_force_repairs_an_equal_version_whose_hooks_json_disagrees(self):
        # #138 P2: the doctor names --force as the fix for this; equal SKILL.md versions must not stop it
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo)
            hooks = dest / "hooks.json"
            hooks.write_text(hooks.read_text().replace(skill_version(SKILL), one_release_behind(skill_version(SKILL)), 1))
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(tree(dest), tree(SKILL))

    def test_an_unparseable_vendored_version_is_refused_and_named_never_replaced(self):
        # #138 P2: a prerelease or garbled version is not "older"; nothing is deleted and the exit says why
        for bad in ("3.2.20-rc.1", "3..20"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as repo:
                dest = vendor(repo, bad)
                (dest / "untracked-local-notes.md").write_text("keep me\n")
                before = tree(dest)
                proc = install(repo, "--force")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(f"unparseable version {bad!r}", proc.stderr)
                self.assertEqual(tree(dest), before)

    def test_a_failed_copy_leaves_the_old_tree_and_its_untracked_files_intact(self):
        # #138 P1: the old copy is only moved aside once the complete replacement exists
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as repo:
            src = Path(tmp) / "review-gate"
            shutil.copytree(SKILL, src, ignore=shutil.ignore_patterns(".*", "__pycache__"))
            (src / "scripts" / "dangling.py").symlink_to(Path(tmp) / "missing-target.py")  # copytree cannot copy it
            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
            (dest / "untracked-local-notes.md").write_text("keep me\n")
            before = tree(dest)
            proc = subprocess.run([sys.executable, str(src / "scripts" / "install-workflow.py"), "--force"],
                                  cwd=repo, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertEqual(tree(dest), before)
            self.assertIn("could not copy", proc.stderr)
            self.assertEqual([p.name for p in dest.parent.iterdir()], ["review-gate"])  # no temp dir left behind

    def test_a_refresh_killed_between_the_renames_is_recovered_by_the_next_run(self):
        # #138 P1 round 2: SIGKILL after the old copy moved aside and before the new one moved in
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
            killed = install_at_swap(repo, "kill")
            self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stdout + killed.stderr)
            self.assertFalse(dest.exists())  # the window under test
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("recovered", proc.stdout)
            self.assertEqual(tree(dest), tree(SKILL))
            self.assertFalse(dest.with_name("review-gate.old").exists())

    def test_a_leftover_backup_beside_a_present_copy_is_refused_and_both_survive(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
            backup = shutil.copytree(dest, dest.with_name("review-gate.old"))
            before = tree(dest)
            proc = install(repo, "--force")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("review-gate.old is left from an earlier refresh", proc.stderr)
            self.assertEqual((tree(dest), tree(backup)), (before, before))

    @unittest.skipIf(os.geteuid() == 0, "root writes into a read-only directory")
    def test_a_failed_rollback_says_the_copy_is_absent_and_names_the_backup(self):
        # #138 P1 round 2: never "unchanged" when neither rename back worked
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
            try:
                proc = install_at_swap(repo, "readonly")
            finally:
                dest.parent.chmod(0o755)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertNotIn("unchanged", proc.stderr)
            self.assertIn("ABSENT", proc.stderr)
            self.assertRegex(proc.stderr, r"mv \S+/review-gate\.old \S+/review-gate\b")
            self.assertFalse(dest.exists())
            self.assertTrue(dest.with_name("review-gate.old").is_dir())

    def test_overlapping_source_and_destination_are_refused(self):
        # #138 P1: replacing a tree that contains the installer's own skill (or sits inside it) destroys the source
        with tempfile.TemporaryDirectory() as tmp:
            outer = vendor(Path(tmp) / "repo", one_release_behind(skill_version(SKILL)))
            inner = outer / "nested" / "review-gate"  # dest contains source
            shutil.copytree(SKILL, inner, ignore=shutil.ignore_patterns(".*", "__pycache__"))
            src_holder = Path(tmp) / "skill" / "review-gate"  # source contains dest
            shutil.copytree(SKILL, src_holder, ignore=shutil.ignore_patterns(".*", "__pycache__"))
            nested_repo = src_holder / "consumer"
            vendor(nested_repo, one_release_behind(skill_version(SKILL)))
            for installer, repo in ((inner, Path(tmp) / "repo"), (src_holder, nested_repo)):
                with self.subTest(repo=str(repo)):
                    dest = repo / ".claude" / "skills" / "review-gate"
                    before = tree(dest)
                    proc = subprocess.run([sys.executable, str(installer / "scripts" / "install-workflow.py"), "--force"],
                                          cwd=repo, capture_output=True, text=True)
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    # 3.2.21: the preflight over every file destination runs first, so a repo nested inside the skill
                    # is refused as "write" (its workflow destination overlaps the source) before the refresh runs
                    self.assertRegex(proc.stderr, "refusing to (replace|write)")
                    self.assertEqual(tree(dest), before)


class SymlinkedDestinations(unittest.TestCase):
    """3.2.21: the installer never writes through a symlink, and never trusts one before an early return.
    Runs once per walk implementation: the fd walk (POSIX) and the lstat walk (native Windows, 3.2.22)."""

    def launch(self, script, repo, *args):
        return subprocess.run([sys.executable, str(script), *args], cwd=repo, capture_output=True, text=True)

    def install(self, repo, *args):
        return self.launch(INSTALLER, repo, *args)

    # (destination relative to the repo, extra installer flags that make the installer write it)
    DESTINATIONS = (
        (Path(".github") / "workflows" / "review-gate.yml", ()),
        (Path("scripts") / "check-review-gate.py", ()),
        (Path("scripts") / "check-forged-gate-names.py", ()),
        (Path(".github") / "workflows" / "review-gate-doctor.yml", ("--doctor-job",)),
    )

    def test_a_symlinked_destination_is_refused_with_and_without_force_and_its_target_is_untouched(self):
        for rel, extra in self.DESTINATIONS:
            template = (SKILL / "templates" / rel.name) if rel.suffix == ".yml" else (SKILL / "scripts" / rel.name)
            other = COMPATIBLE if rel.name == "check-forged-gate-names.py" else b"other bytes\n"  # a detector main() accepts
            # outside with other bytes, outside with the bytes the installer would write, and inside the repo
            for target, content in (("outside", other), ("outside", template.read_bytes()), ("inside", other)):
                for flags in ((), ("--force",)):
                    with self.subTest(dest=str(rel), target=target, same=content == template.read_bytes(), flags=flags), \
                            tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                        linked = Path(repo) / rel
                        linked.parent.mkdir(parents=True, exist_ok=True)
                        real = (Path(side) if target == "outside" else Path(repo)) / "linked-target.txt"
                        real.write_bytes(content)
                        linked.symlink_to(real)
                        proc = self.install(repo, *flags, *extra)
                        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                        self.assertIn("refusing to write", proc.stderr)
                        self.assertIn("symlink", proc.stderr)
                        self.assertEqual(real.read_bytes(), content)
                        self.assertTrue(linked.is_symlink())

    def test_a_dangling_symlinked_destination_is_not_written_through(self):
        for flags in ((), ("--force",)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                outside = Path(side) / "not-yet.yml"
                linked = Path(repo) / ".github" / "workflows" / "review-gate.yml"
                linked.parent.mkdir(parents=True)
                linked.symlink_to(outside)
                proc = self.install(repo, *flags)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertFalse(outside.exists())

    def test_a_symlinked_parent_directory_is_refused_and_nothing_lands_outside(self):
        for parent in (Path("scripts"), Path(".github")):
            for flags in ((), ("--force",)):
                with self.subTest(parent=str(parent), flags=flags), \
                        tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                    (Path(repo) / parent).symlink_to(side)
                    proc = self.install(repo, *flags)
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("refusing to write", proc.stderr)
                    self.assertEqual(list(Path(side).iterdir()), [])

    def test_a_non_directory_ancestor_is_refused_before_anything_is_written(self):
        # a regular file (or a link to one) where a directory must go: the workflow used to land, then mkdir for
        # scripts/ failed with a traceback, leaving a partial install. `scripts` is the case with an earlier write.
        for ancestor, extra in ((Path("scripts"), ()), (Path(".github"), ()), (Path(".github") / "workflows", ()),
                                (Path(".github") / "workflows", ("--doctor-job",))):
            for kind in ("file", "link-to-file"):
                for flags in ((), ("--force",)):
                    with self.subTest(ancestor=str(ancestor), kind=kind, flags=flags), \
                            tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                        blocker = Path(repo) / ancestor
                        blocker.parent.mkdir(parents=True, exist_ok=True)
                        if kind == "file":
                            blocker.write_bytes(b"not a directory\n")
                        else:
                            (Path(side) / "target").write_bytes(b"not a directory\n")
                            blocker.symlink_to(Path(side) / "target")
                        before = sorted(p.relative_to(repo).as_posix() for p in Path(repo).rglob("*"))
                        proc = self.install(repo, *flags, *extra)
                        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                        self.assertIn("refusing to write", proc.stderr)
                        self.assertNotIn("Traceback", proc.stderr)
                        self.assertEqual(sorted(p.relative_to(repo).as_posix() for p in Path(repo).rglob("*")), before)
                        self.assertEqual(os.listdir(side), ["target"] if kind == "link-to-file" else [])

    def template_for(self, rel):
        return (SKILL / "templates" / rel.name) if rel.suffix == ".yml" else (SKILL / "scripts" / rel.name)

    def test_a_directory_at_a_file_destination_is_refused_and_a_link_inside_it_is_not_written_through(self):
        # 3.2.21 Codex P1: copy2 onto a directory writes <dir>/<src.name>, here a symlink to a file outside the repo
        for rel, extra in self.DESTINATIONS:
            if rel.name == "check-forged-gate-names.py":
                continue  # the detector has its own keep/replace branches before the write; the three below cover each shape
            for flags in ((), ("--force",)):
                with self.subTest(dest=str(rel), flags=flags), \
                        tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                    outside = Path(side) / "outside.txt"
                    outside.write_bytes(b"outside bytes\n")
                    (Path(repo) / rel).mkdir(parents=True)
                    (Path(repo) / rel / rel.name).symlink_to(outside)
                    proc = self.install(repo, *flags, *extra)
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("refusing to write", proc.stderr)
                    self.assertIn("is a directory", proc.stderr)
                    self.assertEqual(outside.read_bytes(), b"outside bytes\n")
                    self.assertTrue((Path(repo) / rel).is_dir())

    def test_a_hardlinked_destination_is_replaced_not_written_through_and_the_other_link_is_untouched(self):
        # 3.2.21 Codex P1: the pathname is inside the repo, but an in-place write truncates the inode both names share
        for rel, extra in self.DESTINATIONS:
            if rel.name == "check-forged-gate-names.py":
                continue
            with self.subTest(dest=str(rel)), \
                    tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                outside = Path(side) / "outside.txt"
                outside.write_bytes(b"outside bytes\n")
                (Path(repo) / rel).parent.mkdir(parents=True, exist_ok=True)
                os.link(outside, Path(repo) / rel)
                proc = self.install(repo, "--force", *extra)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(outside.read_bytes(), b"outside bytes\n")
                self.assertEqual((Path(repo) / rel).read_bytes(), self.template_for(rel).read_bytes())
                self.assertFalse(os.path.samefile(outside, Path(repo) / rel))
                self.assertEqual(os.stat(outside).st_nlink, 1)

    def test_an_installed_file_keeps_the_mode_of_its_source_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as repo:
            self.assertEqual(self.install(repo, "--force").returncode, 0)
            for rel, _ in self.DESTINATIONS[:2]:
                self.assertEqual((Path(repo) / rel).stat().st_mode & 0o777,
                                 self.template_for(rel).stat().st_mode & 0o777, rel)
            for d in (Path(repo) / "scripts", Path(repo) / ".github" / "workflows"):
                self.assertEqual([p.name for p in d.iterdir() if ".new-" in p.name], [])

    def test_a_refused_later_destination_leaves_every_earlier_destination_and_the_vendored_copy_untouched(self):
        # 3.2.21 Codex P2: the workflow, the first three scripts and a vendored-skill refresh used to land before
        # the last script's symlink was refused
        for flags in ((), ("--force",)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                dest = vendor(repo, one_release_behind(skill_version(SKILL)))
                before = tree(dest)
                outside = Path(side) / "outside.txt"
                outside.write_bytes(b"outside bytes\n")
                (Path(repo) / "scripts").mkdir()
                (Path(repo) / "scripts" / "lint-review-body.py").symlink_to(outside)  # the LAST script destination
                proc = self.install(repo, *flags)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("refusing to write", proc.stderr)
                self.assertEqual(outside.read_bytes(), b"outside bytes\n")
                self.assertFalse((Path(repo) / ".github").exists())
                self.assertEqual(sorted(p.name for p in (Path(repo) / "scripts").iterdir()), ["lint-review-body.py"])
                self.assertEqual(tree(dest), before)

    def test_a_vendored_copy_symlinked_to_the_running_skill_is_refused_and_the_skill_is_untouched(self):
        # 3.2.21: dest.resolve() == skill_root returned True before the symlink check, so this reported success
        before = tree(SKILL)
        for flags in ((), ("--force",)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as repo:
                (Path(repo) / ".claude" / "skills").mkdir(parents=True)
                link = Path(repo) / ".claude" / "skills" / "review-gate"
                link.symlink_to(SKILL)
                proc = self.install(repo, *flags)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("refusing to replace", proc.stderr)
                self.assertTrue(link.is_symlink())
                self.assertEqual(tree(SKILL), before)

    def test_a_symlinked_claude_or_skills_parent_is_refused_even_when_nothing_is_vendored(self):
        # 3.2.22 Codex P2: exists()/is_dir() follow the link, so an absent review-gate dir read as "nothing vendored"
        # and the installer reported success with .claude or .claude/skills pointing outside the repo
        def snapshot(d):  # every path, dotfiles included, with file bytes
            return {p.relative_to(d).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(Path(d).rglob("*"))}

        for linked in (Path(".claude"), Path(".claude") / "skills"):
            for vendored in (False, True):  # absent review-gate dir, and an older copy present behind the link
                for flags in ((), ("--force",)):
                    with self.subTest(linked=str(linked), vendored=vendored, flags=flags), \
                            tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as repo:
                        outside = Path(side) / "target"  # what the link reaches: it must hold `skills/` or `review-gate/`
                        if vendored:
                            vendor(Path(side) / "holder", one_release_behind(skill_version(SKILL)))
                            outside = Path(side) / "holder" / (".claude" if linked.name == ".claude" else ".claude/skills")
                        else:
                            outside.mkdir(parents=True)
                        if linked.name == "skills":
                            (Path(repo) / ".claude").mkdir()
                        (Path(repo) / linked).symlink_to(outside)
                        before_outside, before_repo = snapshot(side), snapshot(repo)
                        proc = self.install(repo, *flags)
                        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                        self.assertIn("refusing to replace", proc.stderr)
                        self.assertIn(f"{Path(repo).resolve() / linked} is a symlink", proc.stderr)  # names the component
                        self.assertEqual(snapshot(side), before_outside)  # nothing written outside the repo
                        self.assertEqual(snapshot(repo), before_repo)  # and nothing written inside it either
                        self.assertTrue((Path(repo) / linked).is_symlink())

    def test_a_symlinked_skills_parent_is_refused_and_the_external_copy_survives(self):
        # #138 P1: a shared install reached through .claude/skills -> elsewhere must never be deleted
        with tempfile.TemporaryDirectory() as shared, tempfile.TemporaryDirectory() as repo:
            external = vendor(shared, one_release_behind(skill_version(SKILL)))
            (external / "untracked-local-notes.md").write_text("keep me\n")
            before = tree(external)
            (Path(repo) / ".claude").mkdir()
            (Path(repo) / ".claude" / "skills").symlink_to(external.parent)
            proc = self.install(repo, "--force")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("refusing to replace", proc.stderr)
            self.assertEqual(tree(external), before)

    def test_a_symlinked_vendored_copy_is_refused_and_its_target_survives(self):
        with tempfile.TemporaryDirectory() as shared, tempfile.TemporaryDirectory() as repo:
            external = vendor(shared, one_release_behind(skill_version(SKILL)))
            before = tree(external)
            (Path(repo) / ".claude" / "skills").mkdir(parents=True)
            (Path(repo) / ".claude" / "skills" / "review-gate").symlink_to(external)
            proc = self.install(repo, "--force")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("refusing to replace", proc.stderr)
            self.assertEqual(tree(external), before)

    def test_a_symlinked_copy_reporting_the_current_version_is_refused_with_and_without_force(self):
        # 3.2.20 (hub cop P1): confinement runs before the version compare, so a symlinked copy that reports
        # the release (or newer) cannot read as "current" and be skipped.
        for version in (skill_version(SKILL), "99.0.0"):
            for flags in ((), ("--force",)):
                with self.subTest(version=version, flags=flags), \
                        tempfile.TemporaryDirectory() as shared, tempfile.TemporaryDirectory() as repo:
                    external = vendor(shared, version)
                    before = tree(external)
                    (Path(repo) / ".claude" / "skills").mkdir(parents=True)
                    (Path(repo) / ".claude" / "skills" / "review-gate").symlink_to(external)
                    proc = self.install(repo, *flags)
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("refusing to replace", proc.stderr)
                    self.assertEqual(tree(external), before)

    def test_a_real_claude_skills_tree_without_a_vendored_copy_still_installs(self):
        with tempfile.TemporaryDirectory() as repo:
            (Path(repo) / ".claude" / "skills").mkdir(parents=True)
            proc = self.install(repo)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((Path(repo) / ".github" / "workflows" / "review-gate.yml").is_file())
            self.assertFalse((Path(repo) / ".claude" / "skills" / "review-gate").exists())

    WALK = "_first_symlink"  # LstatWalk below swaps in the lstat walk; the dispatcher is covered by the subprocess tests

    def test_first_symlink_walks_and_stops_at_the_first_absent_component(self):
        mod = installer()
        walk = getattr(mod, self.WALK)
        with tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            dest = root / ".claude" / "skills" / "review-gate"
            self.assertIsNone(walk(root, dest))  # all absent
            (root / ".claude").mkdir()
            self.assertIsNone(walk(root, dest))  # partly present
            (root / ".claude" / "skills").symlink_to(side)
            self.assertEqual(walk(root, dest), root / ".claude" / "skills")
            (root / ".claude" / "skills").unlink()
            (root / ".claude" / "skills").mkdir()
            dest.symlink_to(side)  # the final component itself
            self.assertEqual(walk(root, dest), dest)
            dest.unlink()
            dest.mkdir()
            self.assertIsNone(walk(root, dest))  # a real tree is clean
            (root / "file").write_text("x")
            self.assertIsNone(walk(root, root / "file" / "below"))  # below a non-directory: nothing to link

    def test_real_files_still_install_and_a_forced_reinstall_stays_real(self):
        with tempfile.TemporaryDirectory() as repo:
            for flags in ((), ("--force",), ("--force", "--doctor-job")):
                proc = self.install(repo, *flags)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for rel, _ in self.DESTINATIONS:
                self.assertTrue((Path(repo) / rel).is_file() and not (Path(repo) / rel).is_symlink(), rel)

    def test_an_installer_run_from_its_own_vendored_copy_still_installs(self):
        # the equal-to-skill-root early return survives, now behind the symlink check: a REAL vendored directory
        with tempfile.TemporaryDirectory() as repo:
            vendor(repo)
            vendored_installer = Path(repo) / ".claude" / "skills" / "review-gate" / "scripts" / "install-workflow.py"
            before = tree(vendored_installer.parents[1])
            proc = self.launch(vendored_installer, repo, "--force")  # LstatWalk subclass launches it through LSTAT_RUNNER
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(tree(vendored_installer.parents[1]), before)
            self.assertTrue((Path(repo) / ".github" / "workflows" / "review-gate.yml").is_file())



class SymlinkedDestinationsLstatWalk(SymlinkedDestinations):
    """The same tests with the fd walk made unavailable, as on native Windows: every refusal must be identical."""
    WALK = "_first_symlink_lstat"

    def launch(self, script, repo, *args):
        return subprocess.run([sys.executable, "-c", LSTAT_RUNNER, str(script), *args],
                              cwd=repo, capture_output=True, text=True)


def junction_stat(real_stat):
    """What native Windows reports for an NTFS junction: a directory (not S_ISLNK) with the reparse attribute set.
    Only the OS boundary (lstat) is emulated; the directory itself is real."""
    return types.SimpleNamespace(st_mode=real_stat.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)


class WindowsReparsePointLstatWalk(unittest.TestCase):
    """3.2.22 Codex P1: before Python 3.12 there is no os.path.isjunction, so a junction (S_ISLNK false) passed the
    lstat walk. An intra-repo junction let --force delete shared untracked files and an absent-vendor run exit 0."""

    JUNCTIONS = (Path(".claude"), Path(".claude") / "skills", Path(".claude") / "skills" / "review-gate")

    def test_the_walk_refuses_a_reparse_point_anywhere_down_the_path_and_accepts_a_plain_directory(self):
        mod = installer()
        mod._fd_walk_supported = lambda: False  # as on native Windows, so _dest_problem takes the lstat walk
        real = os.lstat
        for linked in self.JUNCTIONS:
            with self.subTest(linked=str(linked)), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                dest = root / ".claude" / "skills" / "review-gate"
                dest.mkdir(parents=True)
                junction = root / linked
                plain = types.SimpleNamespace(st_mode=real(junction).st_mode, st_file_attributes=0)  # Windows, not a link

                def fake(path, *a, _junction=junction, **k):
                    return junction_stat(real(path, *a, **k)) if Path(path) == _junction else real(path, *a, **k)

                with mock.patch.object(os, "lstat", fake):
                    self.assertEqual(mod._first_symlink_lstat(root, dest), junction)
                    self.assertEqual(mod._dest_problem(SKILL, root, dest),
                                     f"{junction} is a symlink, so what it reaches is not this repo's")
                with mock.patch.object(os, "lstat", lambda path, *a, **k: plain if Path(path) == junction else real(path, *a, **k)):
                    self.assertIsNone(mod._first_symlink_lstat(root, dest))

    def test_a_junction_is_refused_by_the_real_installer_and_nothing_is_deleted_or_written(self):
        def snapshot(d):  # every path, dotfiles included, with file bytes
            return {p.relative_to(d).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(Path(d).rglob("*"))}

        for linked in self.JUNCTIONS:
            for vendored in (False, True):  # absent review-gate dir, and an older copy (plus untracked notes) present
                if linked.name == "review-gate" and not vendored:
                    continue  # nothing there to be a junction
                for flags in ((), ("--force",)):
                    with self.subTest(linked=str(linked), vendored=vendored, flags=flags), \
                            tempfile.TemporaryDirectory() as repo:
                        if vendored:
                            dest = vendor(repo, one_release_behind(skill_version(SKILL)))
                            (dest / "untracked-local-notes.md").write_text("keep me\n")
                        else:
                            (Path(repo) / ".claude" / "skills").mkdir(parents=True)
                        before = snapshot(repo)
                        proc = subprocess.run(
                            [sys.executable, "-c", REPARSE_RUNNER, str(INSTALLER), str(linked), *flags],
                            cwd=repo, capture_output=True, text=True)
                        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                        self.assertIn("refusing to replace", proc.stderr)
                        self.assertIn(f"{Path(repo).resolve() / linked} is a symlink", proc.stderr)
                        self.assertEqual(snapshot(repo), before)  # nothing deleted, nothing written (no .github, no scripts)


class NoFdWalkPlatform(unittest.TestCase):
    """3.2.22 Codex P1: without os.O_NOFOLLOW (native Windows) the installer used to raise before installing."""

    def drop_os_attr(self, name):
        saved = getattr(os, name)
        delattr(os, name)
        self.addCleanup(setattr, os, name, saved)

    def test_the_capability_helper_follows_the_os_module(self):
        mod = installer()
        self.assertEqual(mod._fd_walk_supported(), all(
            [hasattr(os, "O_NOFOLLOW"), hasattr(os, "O_DIRECTORY"), os.open in os.supports_dir_fd,
             os.stat in os.supports_dir_fd, os.stat in os.supports_follow_symlinks]))
        for name in ("O_NOFOLLOW", "O_DIRECTORY"):
            if hasattr(os, name):
                with self.subTest(missing=name):
                    saved = getattr(os, name)
                    delattr(os, name)
                    try:
                        self.assertFalse(mod._fd_walk_supported())
                    finally:
                        setattr(os, name, saved)

    def test_dest_problem_still_refuses_a_link_and_accepts_a_real_tree_without_o_nofollow(self):
        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("this platform has no O_NOFOLLOW to remove; the lstat walk is the only walk here")
        mod = installer()
        self.drop_os_attr("O_NOFOLLOW")
        self.assertFalse(mod._fd_walk_supported())
        with tempfile.TemporaryDirectory() as side, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            dest = root / ".claude" / "skills" / "review-gate"
            self.assertIsNone(mod._dest_problem(SKILL, root, dest))  # absent
            (root / ".claude" / "skills").mkdir(parents=True)
            self.assertIsNone(mod._dest_problem(SKILL, root, dest))  # a real tree
            (root / ".claude" / "skills").rmdir()
            (root / ".claude").rmdir()
            (root / ".claude").symlink_to(side)
            self.assertIn(f"{root / '.claude'} is a symlink", mod._dest_problem(SKILL, root, dest))


class DoctorVersionParity(unittest.TestCase):
    """The doctor FAILS when the vendored skill's files differ from upstream main (5.0.0) or its own versions disagree."""

    def no_gh(self):
        return upstream_env(self)  # upstream serves this skill's own version and digest

    def test_vendored_copy_one_release_behind_fails_without_strict_and_prints_the_fix(self):
        with tempfile.TemporaryDirectory() as repo:
            old = one_release_behind(skill_version(SKILL))
            vendor(repo, old)
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertEqual(proc.returncode, 1, proc.stdout)
            want = skill_version(SKILL)
            self.assertIn(f"FAIL .claude/skills/review-gate is {old}, upstream is {want} and its files differ; "
                          f"update, then commit: {upstream_fixture.SHARED.fix_command(want)}", proc.stdout)

    def test_hooks_json_disagreeing_with_skill_md_fails(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo)
            hooks = dest / "hooks.json"
            hooks.write_text(hooks.read_text().replace(skill_version(SKILL), one_release_behind(skill_version(SKILL)), 1))
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("FAIL .claude/skills/review-gate/hooks.json", proc.stdout)

    def test_deeply_nested_hooks_json_fails_without_a_traceback(self):
        """claude-sonnet on fafc9fa: json.loads raised RecursionError through hooks_version."""
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo)
            install(repo)
            (dest / "hooks.json").write_text("[" * 200000)
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertNotIn("Traceback", proc.stdout + proc.stderr)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("FAIL .claude/skills/review-gate/hooks.json is unreadable (", proc.stdout)  # wording varies by Python

    def test_unparseable_vendored_version_fails_naming_it_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as repo:
            vendor(repo, "3..20")
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("FAIL unparseable version '3..20'", proc.stdout)
            self.assertNotIn("Traceback", proc.stderr)

    def test_current_vendored_copy_passes(self):
        with tempfile.TemporaryDirectory() as repo:
            vendor(repo)
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh(), "--strict")
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn(f"OK vendored skill .claude/skills/review-gate {skill_version(SKILL)} matches upstream "
                          f"{skill_version(SKILL)}", proc.stdout)

    def run_vendored_doctor(self, repo, dest):
        # the --doctor-job workflow runs the repo's committed copy, so this doctor IS the vendored skill
        return subprocess.run([sys.executable, str(dest / "scripts" / "doctor-review-gate.py"), "--strict"],
                              cwd=repo, capture_output=True, text=True, env=self.no_gh())

    def test_vendored_doctor_fails_its_own_hooks_json_mismatch(self):
        # SKILLS-DOCTOR-SELF-1: 3.2.19-3.3.0 returned True before any check when run from the vendored copy
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo)
            install(repo)
            hooks = dest / "hooks.json"
            hooks.write_text(hooks.read_text().replace(skill_version(SKILL), "0.0.0", 1))
            proc = self.run_vendored_doctor(repo, dest)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn(f"FAIL .claude/skills/review-gate/hooks.json is 0.0.0, its SKILL.md is {skill_version(SKILL)}; "
                          "replace the whole copy and commit it: aec install skill review-gate, then commit "
                          ".claude/skills/review-gate", proc.stdout)

    def test_matching_vendored_doctor_passes_strict(self):
        with tempfile.TemporaryDirectory() as repo:
            dest = vendor(repo)
            install(repo)
            proc = self.run_vendored_doctor(repo, dest)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(f"OK vendored skill .claude/skills/review-gate {skill_version(SKILL)} matches upstream "
                          f"{skill_version(SKILL)}", proc.stdout)

    def test_doctor_names_the_rerun_command(self):
        with tempfile.TemporaryDirectory() as repo:
            install(repo)
            proc, _ = doctor_script_lines(repo, self.no_gh())
            self.assertIn("does not re-run when a thread is resolved or a review lands", proc.stdout)
            self.assertIn("gh pr edit <n> --remove-label review:high && gh pr edit <n> --add-label review:high",
                          proc.stdout)


class PublicRepoRunbook(unittest.TestCase):
    """3.2.19: installing into a PUBLIC repo prints the Actions-policy runbook (Dec 2, 2026)."""

    def install_with_gh(self, visibility):
        stub_dir = tempfile.TemporaryDirectory()
        self.addCleanup(stub_dir.cleanup)
        gh = Path(stub_dir.name) / "gh"  # third-party CLI stub: answers `gh repo view --json visibility`
        gh.write_text(f"#!/bin/sh\necho {visibility}\n")
        gh.chmod(0o755)
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        env = {**os.environ, "PATH": f"{stub_dir.name}:{os.environ['PATH']}"}
        return subprocess.run([sys.executable, str(INSTALLER)], cwd=repo.name, capture_output=True, text=True, env=env)

    def test_public_repo_prints_the_allowlist_runbook(self):
        out = self.install_with_gh("PUBLIC").stdout
        self.assertIn("PUBLIC repo", out)
        self.assertIn("pull_request_target", out)
        self.assertIn(".github/workflows/review-gate.yml", out)
        self.assertIn("<owner>/<repo>", out)
        self.assertIn("Review Gate - PR #<n>", out)

    def test_private_repo_prints_no_runbook(self):
        self.assertNotIn("PUBLIC repo", self.install_with_gh("PRIVATE").stdout)


if __name__ == "__main__":
    unittest.main()
