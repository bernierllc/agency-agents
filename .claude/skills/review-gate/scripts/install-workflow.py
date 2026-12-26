#!/usr/bin/env python3
"""Copy the review-gate workflow + trusted checker into the current repo."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# the modules it loads live in a vendored, committed skill copy: no __pycache__ there for `git add` to pick up
sys.dont_write_bytecode = True


def _load_shared():
    """check-vendored-skill.py beside this file, by path: `python3 -I` leaves the script directory off sys.path, and
    the name has dashes. It owns the detector exemption and the script list, which the gate checks too."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_vendored_skill", Path(__file__).with_name("check-vendored-skill.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shared = _load_shared()
VENDORED = shared.DETECTOR
KNOWN_OLD = shared.KNOWN_OLD
# Every script copied into a repo's scripts/ (doctor-review-gate.py and the gate read the same tuple).
VENDORED_SCRIPTS = shared.VENDORED_SCRIPTS
WRAPPER = "check-forged-review-gate.py"
# Checked by parsing, never by running: the installer runs on a developer machine and must not execute repo code
# (#105 Codex P1).


def _detector_compatible(path: Path) -> bool:
    return shared._detector_compatible_bytes(path.read_bytes())


def keeps_detector(dest: Path) -> bool:
    """True when dest, a detector differing from this skill's, is one --force keeps (newer or custom aec copy)."""
    return shared.keeps_detector_bytes(dest.read_bytes())


def _backup(dest: Path) -> Path:
    """Save dest beside itself under a name no earlier backup holds (never overwrites one)."""
    data = dest.read_bytes()
    for n in range(1000):
        backup = dest.with_name(dest.name + (".custom.bak" if n == 0 else f".custom.{n}.bak"))
        try:
            with open(backup, "xb") as out:
                out.write(data)
            return backup
        except FileExistsError:
            continue
    raise SystemExit(f"error: 1000 backups of {dest} already exist; clean them up first")


def _check_dest(skill_root: Path, root: Path, dest: Path) -> None:
    """Exit 1 when `dest`, a FILE destination, may not be written: a symlink or outside-repo path (`_dest_problem`),
    or an existing directory (a copy onto one lands inside it, through whatever link it holds, 3.2.21)."""
    problem = _dest_problem(skill_root, root, dest) or ("it is a directory, not a file" if dest.is_dir() else None)
    if problem:
        raise SystemExit(f"error: refusing to write {dest}: {problem}. Nothing was written there.")


def _replace_file(src: Path, dest: Path) -> None:
    """Put src's bytes and mode at dest by writing a freshly created sibling and renaming it over dest. A rename
    swaps the directory entry, so it never writes through a symlink or into a hardlinked inode that another path
    (maybe outside the repo) shares. The stdlib has no atomic safe-copy: copy2 writes in place."""
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.new-", dir=dest.parent)  # O_EXCL: always a new inode
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(src.read_bytes())
        shutil.copystat(src, tmp)  # mode and times, as copy2 did
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass  # the rename already consumed the temp file, so there is nothing to clean up
        raise


def _copy(src: Path, dest: Path, force: bool, skill_root: Path, root: Path) -> bool:
    """Return True if written. Skip existing unless force; never replace a newer or custom vendored detector.
    Exits 1 before touching anything when dest, or a directory above it, is a symlink or leaves the repo, or dest
    is a directory: the exists/is_file calls below follow links, so with or without --force they would read a path
    outside the repo (3.2.21). The write replaces dest by rename (`_replace_file`), never in place."""
    _check_dest(skill_root, root, dest)
    if dest.is_file() and dest.read_bytes() == src.read_bytes():
        print(f"unchanged: {dest}")
        return False
    if src.name == VENDORED and dest.is_file() and keeps_detector(dest):
        print(f"KEPT {dest}: it differs from this skill's copy (vendored from aec) and is not a known "
              f"older version, so it was not overwritten. If yours is older, copy scripts/{VENDORED} "
              "from the newest agents-environment-config by hand.", file=sys.stderr)
        return False
    if src.name == VENDORED and dest.is_file() and force and not _detector_compatible(dest):
        backup = _backup(dest)
        print(f"REPLACED {dest}: the bundled {WRAPPER} cannot run against it; your copy is saved as {backup}.",
              file=sys.stderr)
    elif dest.exists() and not force:
        print(f"already exists: {dest} (pass --force to overwrite)")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    _replace_file(src, dest)
    print(f"wrote {dest}")
    return True


VENDORED_SKILL = Path(".claude") / "skills" / "review-gate"  # a repo-tracked copy of this skill (aec project install)


def skill_version(skill_dir: Path) -> tuple[int, ...] | None:
    """The SKILL.md frontmatter version as an int tuple; None when SKILL.md or its version line is missing.
    Raises ValueError for anything but dotted digits (a prerelease, `3..20`): unknown is never "older"."""
    try:
        m = re.search(r"\A---\n(?:.*\n)*?version:[ \t]*(.*?)[ \t]*\n", (skill_dir / "SKILL.md").read_text())
    except OSError:
        return None
    if m and not re.fullmatch(r"\d+(\.\d+)*", m.group(1)):
        raise ValueError(f"unparseable version {m.group(1)!r} in {skill_dir / 'SKILL.md'}")
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def hooks_version(skill_dir: Path) -> str:
    try:
        return str(json.loads((skill_dir / "hooks.json").read_text()).get("version"))
    except (OSError, ValueError, AttributeError, RecursionError) as e:  # RecursionError: deeply nested JSON
        return f"unreadable ({e})"


def dotted(version: tuple[int, ...] | None) -> str:
    return ".".join(map(str, version)) if version else "unknown"


def _fd_walk_supported() -> bool:
    """True when this platform can walk by directory fd without following links (POSIX). Native Windows has no
    O_NOFOLLOW/O_DIRECTORY and no dir_fd, so `_first_symlink` takes the lstat walk there instead of raising."""
    return (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
            and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
            and os.stat in os.supports_follow_symlinks)


def _first_symlink(root: Path, dest: Path) -> Path | None:
    """The first component below `root`, down to and including `dest`, that is a symlink; None when there is none or
    the path is absent from some point down (nothing below an absent component exists to be linked, 3.2.22: an
    absent `.claude/skills/review-gate` under a symlinked `.claude` used to read as clean). Where the platform allows
    (`_fd_walk_supported`) each directory is opened from its parent's fd with O_NOFOLLOW, so the walk cannot be
    steered through a link swapped in mid-walk; elsewhere the same walk runs by lstat, per path component.
    shortcut: the writes after the walk (mkdir, mkstemp, rename, copytree) address paths on every platform, so a link
    planted between this check and a write is not closed; upgrade by doing those through the same dir fds. The
    lstat walk is not race-safe either."""
    if not _fd_walk_supported():
        return _first_symlink_lstat(root, dest)
    return _first_symlink_fd(root, dest)


def _first_symlink_lstat(root: Path, dest: Path) -> Path | None:
    """`_first_symlink` by path: lstat each component below `root`, refusing a symlink or a Windows reparse point
    (an NTFS junction reads as a plain directory to S_ISLNK, but carries FILE_ATTRIBUTE_REPARSE_POINT in
    `st_file_attributes`, which exists on every Python that has Windows stat; POSIX stat results lack it, so there
    only S_ISLNK applies) and stopping at the first absent component or the first non-directory, exactly where the
    fd walk stops."""
    node = root
    parts = dest.relative_to(root).parts
    for i, part in enumerate(parts):
        node = node / part
        try:
            st = os.lstat(node)
        except FileNotFoundError:
            return None
        except OSError:
            return node  # cannot be inspected (permissions, a name the OS rejects): refuse rather than assume clean
        mode = st.st_mode
        if stat.S_ISLNK(mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return node
        if i == len(parts) - 1 or not stat.S_ISDIR(mode):
            return None
    return None


def _first_symlink_fd(root: Path, dest: Path) -> Path | None:
    node, fd = root, os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = dest.relative_to(root).parts
        for i, part in enumerate(parts):
            node = node / part
            try:
                mode = os.stat(part, dir_fd=fd, follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    return node
                if i == len(parts) - 1 or not stat.S_ISDIR(mode):
                    return None
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return None
            except OSError:
                return node  # ELOOP/ENOTDIR on a directory we just saw: it became a link mid-walk, so refuse
            os.close(fd)
            fd = child
        return None
    finally:
        os.close(fd)


def _dest_problem(skill_root: Path, root: Path, dest: Path) -> str | None:
    """Why `dest` may not be written or deleted (every destination this installer touches goes through here),
    mirroring aec's install chokepoint (aec/lib/filesystem.py
    check_install_paths + confine.escapes, and remove_installed_item's never-delete-the-source guard): no
    symlink from below the repo root down to dest (stricter than aec for dest itself: a vendored copy is a
    tracked directory, so a link there is refused, not replaced), dest inside the repo, no source overlap."""
    link = _first_symlink(root, dest)
    if link:
        return f"{link} is a symlink, so what it reaches is not this repo's"
    for ancestor in dest.relative_to(root).parents:  # a file where a directory must go fails the mkdir after earlier writes
        blocker = root / ancestor
        if ancestor.parts and os.path.lexists(blocker) and not blocker.is_dir():  # links were refused above
            return f"{blocker} exists and is not a directory, so {dest} cannot be created under it"
    real, src = dest.resolve(), skill_root.resolve()
    if root.resolve() not in real.parents:
        return f"{real} is outside {root.resolve()}"
    if src in real.parents or real in src.parents:
        return f"it overlaps this installer's own skill at {src}"
    return None


def refresh_vendored_skill(skill_root: Path, root: Path, force: bool) -> bool:
    """Replace an OLDER repo-tracked copy of this skill as one unit, the way `aec install skill` does, so no
    file from an old release is left beside new ones. The old tree is moved aside only once the complete new
    one exists, and is restored if the swap fails; a run cut off mid-swap is undone by the next run. False (with
    the reason on stderr) when it refused or failed."""
    dest = root / VENDORED_SKILL
    # Confinement before ANY probe or return (3.2.20 for the version compare, 3.2.21 for the equal-to-skill-root and
    # not-a-directory returns, 3.2.22 for an absent dest): exists() and is_dir() follow links, so a symlinked
    # `.claude` or `.claude/skills` must be refused here, with or without --force, even when nothing is vendored
    # and even when the tree it points at is this very skill. The `.old` and staging names below are fixed
    # siblings of this confined dest, so the same check covers their ancestors.
    problem = _dest_problem(skill_root, root, dest)
    if problem:
        print(f"error: refusing to replace {dest}: {problem}. Nothing was changed.", file=sys.stderr)
        return False
    backup = dest.with_name(dest.name + ".old")  # a fixed name, so the next run finds a swap that was cut off
    if backup.exists() or backup.is_symlink():
        problem = "it is a symlink" if backup.is_symlink() else None
        if problem or dest.exists() or dest.is_symlink():
            # refuse rather than delete: fewer lines than a guarded delete, and it may hold the only local edits
            print(f"error: {backup} is left from an earlier refresh{f' ({problem})' if problem else ''}; keep the "
                  f"right copy at {dest}, delete the other, then rerun. Nothing was changed.", file=sys.stderr)
            return False
        backup.rename(dest)
        print(f"recovered {dest} from {backup}, left by an interrupted refresh")
    if not dest.exists():
        return True  # nothing vendored here, and no ancestor is a link (checked above)
    if not dest.is_dir() or dest.resolve() == skill_root:
        return True
    try:
        have, want = skill_version(dest), skill_version(skill_root)
    except ValueError as e:
        print(f"error: {e}; not replacing {dest}. Fix the version line or replace the copy by hand.", file=sys.stderr)
        return False
    if want is None or have is None:
        print(f"error: cannot read the version of {dest if have is None else skill_root}; not replacing it",
              file=sys.stderr)
        return False
    if have > want or (have == want and hooks_version(dest) == dotted(have)):
        return True  # current or newer: never downgrade a copy someone vendored on purpose
    if not force:
        print(f"stale: {VENDORED_SKILL} is {dotted(have)} (hooks.json {hooks_version(dest)}), this release is "
              f"{dotted(want)}; pass --force to replace the whole directory")
        return True
    new = Path(tempfile.mkdtemp(prefix=f".{dest.name}.new-", dir=dest.parent))
    try:
        shutil.copytree(skill_root, new, ignore=shutil.ignore_patterns(".*", "__pycache__"), dirs_exist_ok=True)
    except (OSError, shutil.Error) as e:
        shutil.rmtree(new, ignore_errors=True)  # our own partial temp copy; the old tree was never touched
        print(f"error: could not copy {skill_root} ({e}); {dest} is unchanged", file=sys.stderr)
        return False
    try:
        dest.rename(backup)
    except OSError as e:
        shutil.rmtree(new, ignore_errors=True)  # our own temp copy; dest was never moved
        print(f"error: could not move {dest} aside ({e}); it is unchanged", file=sys.stderr)
        return False
    try:
        new.rename(dest)
    except OSError as e:
        shutil.rmtree(new, ignore_errors=True)  # our own temp copy
        try:
            backup.rename(dest)
        except OSError as e2:
            print(f"error: could not swap in the new copy ({e}) or move the old one back ({e2}); {dest} is ABSENT and "
                  f"the old copy is at {backup}. Restore it: mv {shlex.quote(str(backup))} {shlex.quote(str(dest))} "
                  "(the next run of this installer also does that)", file=sys.stderr)
            return False
        print(f"error: could not swap in the new copy ({e}); {dest} is unchanged", file=sys.stderr)
        return False
    try:
        shutil.rmtree(backup)
    except OSError as e:
        print(f"refreshed {dest}, but the old copy is kept at {backup} ({e}); delete it before committing",
              file=sys.stderr)
    print(f"refreshed {dest} ({dotted(have)} -> {dotted(want)}); commit the whole directory")
    return True


PUBLIC_RUNBOOK = """\
PUBLIC repo: GitHub's Actions event policy (Dec 2, 2026) blocks pull_request_target in public repos by
default, and Review Gate runs on pull_request_target. Before requiring it:
  1. In the org or repo Actions policy (Settings > Actions), allow .github/workflows/review-gate.yml to
     run on pull_request_target for <owner>/<repo>.
  2. Open a test PR and confirm a 'Review Gate - PR #<n>' run appears.
  3. Only then add 'Review Gate' as a required status check."""


def repo_visibility(root: Path) -> str | None:
    """PUBLIC / PRIVATE / INTERNAL from gh, or None when gh is missing or cannot tell."""
    if shutil.which("gh") is None:
        return None
    try:
        out = subprocess.run(["gh", "repo", "view", "--json", "visibility", "-q", ".visibility"], cwd=root,
                             capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"could not read repo visibility ({e})", file=sys.stderr)
        return None
    return out.stdout.strip().upper() or None if out.returncode == 0 else None


def main() -> int:
    if "--print-written" not in sys.argv:
        return install()
    # For the fix command: `written=$(... --print-written)` then `git add -- $written`. Everything else goes to
    # stderr, so stdout is only the repo-relative paths this run wrote, one per line.
    out, sys.stdout = sys.stdout, sys.stderr
    written: list[str] = []
    try:
        rc = install(written)
    finally:
        sys.stdout = out
    print("\n".join(written))
    return rc


def install(written: list[str] | None = None) -> int:
    skill_root = Path(__file__).resolve().parents[1]
    force = "--force" in sys.argv
    workflow_src = skill_root / "templates" / "review-gate.yml"
    doctor_src = skill_root / "templates" / "review-gate-doctor.yml"
    refresh_src = skill_root / "templates" / "review-gate-security-refresh.yml"
    gate_refresh_src = skill_root / "templates" / "review-gate-refresh.yml"
    script_srcs = [skill_root / "scripts" / name for name in VENDORED_SCRIPTS]
    for src in (workflow_src, doctor_src, refresh_src, gate_refresh_src, *script_srcs):
        if not src.is_file():
            print(f"missing: {src}", file=sys.stderr)
            return 1

    root = Path.cwd()
    plan = [(workflow_src, root / ".github" / "workflows" / "review-gate.yml"),  # scripts must live on the default
            *((src, root / "scripts" / src.name) for src in script_srcs),       # branch; the workflow loads that ref
            # re-runs a green gate once an upstream release puts its vendored skill behind (5.0.0)
            (gate_refresh_src, root / ".github" / "workflows" / "review-gate-refresh.yml")]
    doctor_dst = root / ".github" / "workflows" / "review-gate-doctor.yml"
    # opt-in CI drift check; not a required check (see the template header). An installed one is refreshed with the
    # rest, so the printed fix command never needs the flag and never adds the doctor to a repo that did not opt in (5.4.1).
    if "--doctor-job" in sys.argv or doctor_dst.is_file():
        plan.append((doctor_src, doctor_dst))
    # The security lane fails a scan older than the default branch's scan config or policy code; Security Refresh
    # re-fires the scan and the gate when those change. Only a repo with nevar-security-review's scan needs it.
    has_scan = (root / ".github" / "workflows" / "review-gate-security-scan.yml").is_file()
    if has_scan:
        plan.append((refresh_src, root / ".github" / "workflows" / "review-gate-security-refresh.yml"))
    for _, dest in plan:  # one refusal before the first write, so a later bad destination leaves no earlier one changed
        _check_dest(skill_root, root, dest)
    detector = root / "scripts" / VENDORED
    if (not force and detector.is_file() and detector.read_bytes() != (skill_root / "scripts" / VENDORED).read_bytes()
            and not _detector_compatible(detector)):
        # refuse before writing anything: an upgraded wrapper beside this detector fails every gate run
        print(f"error: the bundled {WRAPPER} cannot run against {detector}. Rerun with --force to replace it "
              "(your copy is backed up), or update it from the newest agents-environment-config.",
              file=sys.stderr)
        return 1
    if not refresh_vendored_skill(skill_root, root, force):
        return 1
    for src, dest in plan:
        if _copy(src, dest, force, skill_root, root) and written is not None:
            written.append(dest.relative_to(root).as_posix())
    visibility = repo_visibility(root)
    if visibility == "PUBLIC":
        print(PUBLIC_RUNBOOK)
    elif visibility is None:
        print("Could not read this repo's visibility with gh. If it is public:\n" + PUBLIC_RUNBOOK)
    if not has_scan:
        print("No .github/workflows/review-gate-security-scan.yml: the security lane stays off. After installing "
              "nevar-security-review's scan, rerun this installer to add Security Refresh.")
    print("Review Gate Refresh restarts a gate only with a GitHub App (it never re-runs an old run); without it, the "
          "daily refresh fails listing each PR whose vendored skill fell behind. Set GATE_REFRESH_APP_ID and "
          "GATE_REFRESH_APP_PRIVATE_KEY as Actions secrets (see the workflow header); the doctor reports whether "
          "they are set.")
    print("Runner: the gate and refresh workflows run on vars.CI_RUNNER when it is set (else GitHub-hosted). They hold a "
          "write token and the GATE_REFRESH_APP_* secrets, so CI_RUNNER must name an ephemeral one-job-per-VM runner, or "
          "one that never runs pull-request code, and a Linux runner; check it before merging these files (SKILL.md, 5.4.0). "
          "A repo with review-gate-doctor.yml installed needs the ephemeral kind: that job runs PR code (SKILL.md, 5.4.1).")
    # order matters: Review Gate runs on pull_request_target, read from the default branch only
    print("Next: 1. merge these files to the default branch. 2. Only then add 'Review Gate' as a required status "
          "check on staging/main rulesets; required earlier, the check cannot report and every PR stays blocked.")
    print("Doctor: python3", skill_root / "scripts" / "doctor-review-gate.py", "--expect-default-branch-gate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
