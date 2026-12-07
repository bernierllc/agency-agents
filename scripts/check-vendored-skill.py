#!/usr/bin/env python3
"""Is a repo's vendored review-gate the published one, and are its installed copies that skill's own files?

One implementation, used by:
  - doctor-review-gate.py (the files on disk),
  - the Review Gate job (loaded from the default branch, never the PR head; it reads the head's files as a tree
    listing, so nothing from the PR is executed),
  - merge-guard.py (live check before an agent merge),
  - scripts/generate-manifest.py in claude-skills (the contentDigest it publishes).

A file's identity is its git blob id (sha1 of "blob <len>\\0<bytes>"), so the gate gets every id from one tree
listing. The content digest is sha256 over "<blob id> <path>\\n" lines, sorted by path, for the files a skill
install copies (dotfiles and __pycache__ excluded, as `aec install skill` and install-workflow.py copy them).
Nothing read from a repo or from upstream is ever executed: bytes are hashed, JSON is parsed, the detector is
AST-parsed.

Gate mode: check-vendored-skill.py --repo OWNER/NAME --sha HEAD_SHA (exit 0 current, 1 otherwise).
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

UPSTREAM_REPO = "bernierllc/claude-skills"
# No tags or releases exist; `aec update` moves installs to main (plan CS-VENDORED-BEHIND-BLOCKS, step 1 result).
# A pin model would change this one value.
UPSTREAM_REF = "main"
UPSTREAM_MANIFEST = f"repos/{UPSTREAM_REPO}/contents/skills-manifest.json?ref={UPSTREAM_REF}"
SKILL = "review-gate"
VENDORED_SKILL = ".claude/skills/review-gate"
MANIFEST_LIMIT = 1 << 20  # the manifest is ~18 KB; anything past 1 MB is not it
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")

# Every script install-workflow.py copies into a repo's scripts/ (it and the doctor read this tuple). The workflow
# loads the checkers from the default branch; lint-review-body.py is for authors, and review-gate-refresh.yml loads
# refresh-review-gate.py.
VENDORED_SCRIPTS = ("check-review-gate.py", "check-forged-gate-names.py", "check-forged-review-gate.py",
                    "check-security-scan.py", "check-vendored-skill.py", "lint-review-body.py",
                    "refresh-review-gate.py")
# Installed copies the required gate executes or relies on -> the file in the vendored skill they must equal.
INSTALLED = {".github/workflows/review-gate.yml": "templates/review-gate.yml",
             # deleting or editing it would leave a green gate outliving a release unnoticed
             ".github/workflows/review-gate-refresh.yml": "templates/review-gate-refresh.yml",
             **{f"scripts/{n}": f"scripts/{n}" for n in VENDORED_SCRIPTS}}

# Vendored byte-identical from agents-environment-config. A differing repo copy is replaced (with --force) only
# when it is a known older aec version; a newer or custom one is KEPT, and is the one documented exemption from
# installed-copy parity (keeps_detector).
DETECTOR = "check-forged-gate-names.py"
# sha256 of every aec scripts/check-forged-gate-names.py before dba592db (aec #154). 7dff1b48 is aec
# 46580fa/7561972, the copy review-gate 3.2.0/3.2.1 bundled. Add the old hash on each re-vendor.
KNOWN_OLD = frozenset({
    "7dff1b48f058d0e1d6a0089e0376b768ce44d276a5929a9eb2e1b166d1c32f74",  # aec 46580fa, 7561972
    "f71a599eba2d177c59ac5990a6291475eb48cb2cb6dba730327ba70ed7c5d2db",  # aec b84feda
    "6524947e719fc820bf371527880cab689c65fe71fe84108e1a4e88e3a8c97330",  # aec 9abcdae
    "f4b52a7ed9e44a6921ed17dcc8c99076f0baf4734d7f42879c72cff0abdb4932",  # aec bd3b923
    "38ff18b9ea81d5d952ff7a040207f57308d0610d1882489a8e522e9cd76efcb7",  # aec aa2bbb3
    "9c9bb27b42012952bfb74f82f17e804bf49b6afdc0a21b7d5471513a200438f5",  # aec a9be4dd
    "33315bb0adb6e535ff98ee7105e3fe91fec9797a7d67446c634ab94c814163ce",  # aec 5054ef7
    "06cae65f3e93f2bca211ed248969392d07331a2cd396084d4481ceea56117c65",  # aec dba592db, review-gate 3.2.2/3.2.3
    "ae587812f39f5fe4e8b67feb2f9289aabae0dbc1ceb7022fae0ec07df4047295",  # aec b4a8c9c pin-less map, review-gate 3.2.4-3.2.19
    "15044e42b03aa9005ecda101e09f75814c913b091a3011e3b096fb471ab075ce",  # aec 41f6299, review-gate 3.2.20-3.6.0
    "842398b6969d444707a1d37d1e70575d1b07c96e4ae054000251d4c2b89b18cd",  # c42f5d0, review-gate 3.7.0-3.9.7 (pinned a repo-specific name)
})
# What the bundled wrapper and security lane (check-security-scan.py: job_run_id) call on the detector.
WRAPPER_FUNCS = {"forged": 3, "_gh_run_lookup": 1, "_load_check_runs": 1, "job_run_id": 1}  # name -> positional args used


class Unverified(Exception):
    """Upstream (or the PR head) could not be read completely; never treated as current."""


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def skipped(rel: str) -> bool:
    """Not part of an installed skill: what `aec install skill` and install-workflow.py leave out."""
    return any(part.startswith(".") or part == "__pycache__" for part in rel.split("/"))


def digest(ids: dict[str, str]) -> str:
    """The content digest of a skill given {posix relative path: git blob id}."""
    lines = "".join(f"{ids[p]} {p}\n" for p in sorted(ids))
    return "sha256:" + hashlib.sha256(lines.encode()).hexdigest()


def dir_ids(root: Path) -> dict[str, str]:
    """{relative path: blob id} for a skill directory on disk. A symlink is hashed as its target text, as git
    stores it, so it never matches a real file."""
    ids = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if skipped(rel) or (path.is_dir() and not path.is_symlink()):
            continue
        ids[rel] = blob_id(os.readlink(path).encode() if path.is_symlink() else path.read_bytes())
    return ids


def dir_digest(root: Path) -> str:
    return digest(dir_ids(root))


def tracked_digest(root: Path) -> str:
    """The digest of the files git tracks under root (what a clone, and so `aec install skill`, ships), hashed
    from the working tree. Untracked build output such as node_modules never counts."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "."],
                         capture_output=True, check=True).stdout
    ids = {}
    for rel in filter(None, out.decode().split("\0")):
        path = root / rel
        if skipped(rel) or not path.exists() and not path.is_symlink():
            continue  # deleted in the working tree: not shipped by the commit that removes it
        ids[rel] = blob_id(os.readlink(path).encode() if path.is_symlink() else path.read_bytes())
    return digest(ids)


def _detector_compatible_bytes(data: bytes) -> bool:
    """True when the detector defines what the bundled wrapper calls, with call-compatible signatures, and a
    PROTECTED dict literal with a non-empty `Review Gate` entry. Parsed, never run."""
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError, RecursionError):  # RecursionError: a very deep expression
        return False
    funcs, protected = {}, None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            funcs[node.name] = node.args
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "PROTECTED" for t in node.targets):
            protected = node.value
    for name, used in WRAPPER_FUNCS.items():
        args = funcs.get(name)
        if args is None:
            return False
        if any(d is None for d in args.kw_defaults):
            return False  # a required keyword-only arg the wrapper never passes
        positional = args.posonlyargs + args.args
        required = len(positional) - len(args.defaults)
        if not (required <= used <= len(positional) or (args.vararg and required <= used)):
            return False
    if not isinstance(protected, ast.Dict):
        return False
    entry = next((v for k, v in zip(protected.keys, protected.values)
                  if isinstance(k, ast.Constant) and k.value == "Review Gate"), None)
    return isinstance(entry, ast.Set) and bool(entry.elts)


def keeps_detector_bytes(data: bytes) -> bool:
    """True when a detector differing from the skill's is one --force keeps (a newer or custom aec copy)."""
    return hashlib.sha256(data).hexdigest() not in KNOWN_OLD and _detector_compatible_bytes(data)


def installed_problems(skill_ids: dict[str, str], installed_ids: dict[str, str | None], read_detector,
                       where: str = VENDORED_SKILL) -> list[str]:
    """Installed copies that are not the vendored skill's own file. skill_ids is the vendored skill's
    {path: blob id}; installed_ids maps each INSTALLED path to its blob id (None when absent); read_detector()
    returns the installed detector's bytes, read only when that file differs."""
    problems = []
    for installed, source in INSTALLED.items():
        have, want = installed_ids.get(installed), skill_ids.get(source)
        if want is None:
            problems.append(f"{where}/{source} is missing")
        elif have is None:
            problems.append(f"{installed} is missing")
        elif have != want and not (installed == f"scripts/{DETECTOR}" and keeps_detector_bytes(read_detector())):
            problems.append(f"{installed} differs from {where}/{source}")
    return problems


def _gh_get(path: str, raw: bool = False) -> bytes:
    args = ["gh", "api", path] + (["-H", "Accept: application/vnd.github.raw"] if raw else [])
    try:
        proc = subprocess.run(args, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unverified(f"gh api {path}: {e}") from e
    if proc.returncode != 0:
        raise Unverified(f"gh api {path}: {proc.stderr.decode(errors='replace').strip()[:200] or 'failed'}")
    return proc.stdout


def _anonymous_manifest() -> bytes:
    req = urllib.request.Request(f"https://api.github.com/{UPSTREAM_MANIFEST}",
                                 headers={"Accept": "application/vnd.github.raw", "User-Agent": "review-gate"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read(MANIFEST_LIMIT + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Unverified(f"anonymous read of {UPSTREAM_MANIFEST}: {e}") from e
    return body


def parse_upstream(body: bytes) -> tuple[str, str]:
    """(version, contentDigest) of review-gate from skills-manifest.json bytes, or Unverified."""
    if len(body) > MANIFEST_LIMIT:
        raise Unverified("upstream skills-manifest.json is larger than 1 MB")
    try:
        entry = json.loads(body)["skills"][SKILL]
        version, content = entry["version"], entry["contentDigest"]
    except (ValueError, RecursionError, KeyError, TypeError) as e:
        raise Unverified(f"upstream skills-manifest.json has no readable {SKILL} entry ({type(e).__name__})") from e
    if not (isinstance(version, str) and re.fullmatch(r"\d+(\.\d+)*", version)):
        raise Unverified(f"upstream {SKILL} version {version!r} is malformed")
    if not (isinstance(content, str) and DIGEST_RE.fullmatch(content)):
        raise Unverified(f"upstream {SKILL} contentDigest {content!r} is malformed")
    return version, content


def read_upstream() -> tuple[str, str]:
    """(version, contentDigest) from claude-skills main: authenticated through gh, then the same URL anonymously.
    The manifest is parsed as data. Every failure raises Unverified."""
    reasons = []
    for read in (lambda: _gh_get(UPSTREAM_MANIFEST, raw=True), _anonymous_manifest):
        try:
            return parse_upstream(read())
        except Unverified as e:
            reasons.append(str(e))
    raise Unverified("; ".join(reasons))


def fix_command(want: str) -> str:
    """The one command, run from the repo root, that brings a repo to upstream and commits only what it wrote."""
    return (f"aec update && aec install skill {SKILL} && "
            f"written=$(python3 {VENDORED_SKILL}/scripts/install-workflow.py --force --doctor-job --print-written) && "
            f"git add -- {VENDORED_SKILL} $written && "
            f'git commit -m "chore(review-gate): update vendored skill to {want}" -- {VENDORED_SKILL} $written')


def skill_dir(repo: str) -> str:
    """Where a repo keeps the skill its gate runs: upstream holds the source itself, every other repo a vendored copy."""
    return SKILL if repo.lower() == UPSTREAM_REPO else VENDORED_SKILL


def _tree(repo: str, sha: str) -> list[dict]:
    """The entries of one recursive tree listing, or Unverified when it is unreadable or truncated."""
    try:
        tree = json.loads(_gh_get(f"repos/{repo}/git/trees/{sha}?recursive=1"))
        entries, truncated = tree["tree"], tree["truncated"]
    except (ValueError, RecursionError, KeyError, TypeError) as e:
        raise Unverified(f"the tree of {sha} in {repo} is unreadable ({type(e).__name__})") from e
    if truncated is not False:
        raise Unverified(f"the tree of {sha} in {repo} is truncated by the API, so the skill cannot be read whole")
    return entries


def _skill_blobs(entries: list[dict], prefix: str, sha: str, installed: dict[str, str | None] | None = None):
    """{path under prefix: blob id} from tree entries; fills `installed` from the same listing. A submodule or
    other non-file entry where a file belongs raises Unverified."""
    skill: dict[str, str] = {}
    for e in entries:
        path, kind = e.get("path"), e.get("type")
        if not isinstance(path, str):
            raise Unverified(f"a tree entry of {sha} has no path")
        inside = path.startswith(prefix) and not skipped(path[len(prefix):])
        if kind == "tree" or not (inside or (installed is not None and path in installed)):
            continue
        if kind != "blob" or not isinstance(e.get("sha"), str):
            raise Unverified(f"{path} at {sha} is a {kind}, not a file")
        if inside:
            skill[path[len(prefix):]] = e["sha"]
        else:
            installed[path] = e["sha"]
    return skill


def _commit_tree(pin: str) -> str:
    """The tree of upstream commit `pin`. The Trees API also accepts a tree id, which no submodule can check out,
    so the pin is resolved as a commit first; anything else raises Unverified."""
    try:
        commit = json.loads(_gh_get(f"repos/{UPSTREAM_REPO}/git/commits/{pin}"))
        tree = commit["tree"]["sha"]
        if commit["sha"] != pin or not (isinstance(tree, str) and re.fullmatch(r"[0-9a-f]{40}", tree)):
            raise ValueError("not this commit")
    except (ValueError, RecursionError, KeyError, TypeError) as e:
        raise Unverified(f"{pin} is not a readable commit ({type(e).__name__})") from e
    return tree


def head_ids(repo: str, sha: str) -> tuple[dict[str, str] | None, dict[str, str | None], str | None]:
    """From one recursive tree listing of the PR head: the skill's {path: blob id} (None when the head has none),
    each INSTALLED path's blob id, and the gitlink ("<path>@<commit>") the skill came through, if any.

    A repo may vendor the skill through a git submodule (agents-environment-config keeps .claude/skills as a
    gitlink to claude-skills). The listing then holds one commit entry covering the skill's path and no files
    under it, so the skill is read from that commit's tree in upstream. Git objects are content-addressed, so a
    commit upstream serves is the content the submodule checks out, whatever URL .gitmodules names; a commit
    upstream cannot serve raises Unverified. A truncated listing, or a submodule or other non-file entry where a
    file belongs, raises Unverified."""
    entries = _tree(repo, sha)
    prefix = skill_dir(repo) + "/"
    gitlink = next((e for e in entries if e.get("type") == "commit" and isinstance(e.get("path"), str)
                    and prefix.startswith(e["path"] + "/")), None)
    installed: dict[str, str | None] = dict.fromkeys(INSTALLED)
    skill = _skill_blobs(entries, prefix, sha, installed)
    if gitlink is None:
        return (skill or None), installed, None
    pin = gitlink.get("sha")
    if not (isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{40}", pin)):
        raise Unverified(f"the submodule at {gitlink['path']} in {sha} has no readable commit")
    where = f"{gitlink['path']}@{pin[:12]}"
    try:
        skill = _skill_blobs(_tree(UPSTREAM_REPO, _commit_tree(pin)), prefix[len(gitlink["path"]) + 1:], pin)
    except Unverified as e:
        raise Unverified(f"the submodule at {gitlink['path']} pins {pin}, which {UPSTREAM_REPO} cannot serve: {e}") from e
    return (skill or None), installed, where


def _blob(repo: str, blob: str) -> bytes:
    try:
        data = json.loads(_gh_get(f"repos/{repo}/git/blobs/{blob}"))
        return base64.b64decode(data["content"])
    except (ValueError, KeyError, TypeError) as e:
        raise Unverified(f"blob {blob} is unreadable ({type(e).__name__})") from e


def check_head(repo: str, sha: str) -> list[str]:
    """FAIL/UNVERIFIED lines for a PR head (empty when current). The digest is the head's own, so the PR that
    updates the vendored skill passes; only this default-branch code runs. Upstream itself is the source, so only
    its installed copies are compared (with its own review-gate/), never a digest."""
    is_self = skill_dir(repo) == SKILL
    if is_self:
        fix = f"copy {SKILL}/scripts/<name> to scripts/ and {SKILL}/templates/review-gate.yml to .github/workflows/"
    else:
        try:
            version, want = read_upstream()
        except Unverified as e:
            return [f"UNVERIFIED upstream: {e}. Re-run the check; an unreadable upstream is never current"]
        fix = fix_command(version)
    try:
        skill, installed, gitlink = head_ids(repo, sha)
    except Unverified as e:
        return [f"UNVERIFIED head: {e}"]
    shown = skill_dir(repo)
    if gitlink:
        path = gitlink.split("@")[0]
        shown = f"{VENDORED_SKILL} (submodule {gitlink})"
        # the submodule replaces `aec install skill`; the installed copies are regenerated from it as fix_command does
        fix = (f"move the submodule to {UPSTREAM_REPO} {UPSTREAM_REF} and re-install from it: "
               # the upstream URL, never `origin`: a fork or mirror there would run its own installer next
               f"git -C {path} fetch https://github.com/{UPSTREAM_REPO}.git {UPSTREAM_REF} && "
               f"git -C {path} checkout FETCH_HEAD && "
               f"written=$(python3 {VENDORED_SKILL}/scripts/install-workflow.py --force --doctor-job --print-written) && "
               f"git add -- {path} $written && "
               f'git commit -m "chore(review-gate): update vendored skill submodule" -- {path} $written')
    if skill is None:
        return [f"FAIL {shown} is not committed at {sha[:12]}. Fix: {fix}"]
    if not is_self and digest(skill) != want:
        return [f"FAIL {shown} does not match upstream {SKILL} {version} ({digest(skill)[:19]}… != "
                f"{want[:19]}…). Fix: {fix}"]
    detector = installed.get(f"scripts/{DETECTOR}")
    problems = installed_problems(skill, installed, lambda: _blob(repo, detector), skill_dir(repo))
    return [f"FAIL {p}; the gate runs the installed copies. Fix: {fix}" for p in problems]


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    if set(args) != {"--repo", "--sha"} or len(argv) != 4:
        print("usage: check-vendored-skill.py --repo OWNER/NAME --sha HEAD_SHA", file=sys.stderr)
        return 2
    try:
        lines = check_head(args["--repo"], args["--sha"])
    except Unverified as e:  # a detector blob read
        lines = [f"UNVERIFIED head: {e}"]
    for line in lines:
        print(line)
    if not lines:
        print(f"OK vendored {SKILL} matches upstream and its installed copies match it")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
