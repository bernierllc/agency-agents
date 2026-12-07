"""A fake upstream for the vendored-behind tests: `gh` and `aec` on PATH, no network.

`gh api <manifest> -H Accept: raw` serves a skills-manifest.json whose review-gate entry names the version and
contentDigest given, and with FAKE_REPO set, `git/trees/<sha>?recursive=1` and `git/blobs/<id>` are served from that
real git repo (the PR head the gate reads), as is `api --silent <repo>/contents/<path>` (exit 0 when `main` has
the file, HTTP 502 with FAKE_PROBE_ERROR); with FAKE_UPSTREAM_GIT set, Git Data API reads of the upstream repo
(trees, blobs and `git/commits/<sha>`, a commit only) are served from that git repo instead (a submodule pin); every other gh call fails (the doctor reads that as
unverified, never a FAIL). `aec install
skill review-gate` replaces .claude/skills/review-gate with a copy of the upstream skill directory, as the real aec
does from its claude-skills submodule; `aec update` is a no-op. Both are stand-ins for tools outside this repo.
The anonymous fallback is pointed at a closed local port, so an unreadable upstream stays unreadable.
"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]


def shared():
    spec = importlib.util.spec_from_file_location("check_vendored_skill", SKILL / "scripts" / "check-vendored-skill.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SHARED = shared()

FAKE_GH = f"""#!{sys.executable}
import os, sys
a = sys.argv[1:]
if a[:2] == ["api", {SHARED.UPSTREAM_MANIFEST!r}] and os.path.exists(os.environ["FAKE_MANIFEST"]):
    sys.stdout.buffer.write(open(os.environ["FAKE_MANIFEST"], "rb").read()); sys.exit(0)
repo = os.environ.get("FAKE_REPO")  # the PR head's git objects, served as the Git Data API does
if os.environ.get("FAKE_UPSTREAM_GIT") and len(a) == 2 and a[1].startswith({f"repos/{SHARED.UPSTREAM_REPO}/git/"!r}):
    repo = os.environ["FAKE_UPSTREAM_GIT"]  # upstream's own objects: a submodule pin is read there
if repo and len(a) == 2 and a[0] == "api" and "/git/trees/" in a[1] and a[1].endswith("?recursive=1"):
    import json, subprocess
    sha = a[1].split("/git/trees/")[1].split("?")[0]
    out = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-t", "-z", sha], capture_output=True, check=True).stdout
    tree = []
    for rec in filter(None, out.decode().split("\\0")):
        meta, path = rec.split("\\t", 1)
        mode, kind, obj = meta.split()
        tree.append({{"path": path, "mode": mode, "type": kind, "sha": obj}})
    print(json.dumps({{"sha": sha, "tree": tree, "truncated": bool(os.environ.get("FAKE_TRUNCATED"))}})); sys.exit(0)
if repo and len(a) == 2 and a[0] == "api" and "/git/commits/" in a[1]:  # a commit only, as the API: 404 for a tree
    import json, subprocess
    sha = a[1].rsplit("/", 1)[1]
    kind = subprocess.run(["git", "-C", repo, "cat-file", "-t", sha], capture_output=True, text=True).stdout.strip()
    if kind == "commit":
        tree = subprocess.run(["git", "-C", repo, "rev-parse", sha + "^{{tree}}"], capture_output=True, text=True,
                              check=True).stdout.strip()
        print(json.dumps({{"sha": sha, "tree": {{"sha": tree}}}})); sys.exit(0)
if repo and len(a) == 2 and a[0] == "api" and "/git/blobs/" in a[1]:
    import base64, json, subprocess
    data = subprocess.run(["git", "-C", repo, "cat-file", "blob", a[1].rsplit("/", 1)[1]], capture_output=True,
                          check=True).stdout
    print(json.dumps({{"content": base64.b64encode(data).decode(), "encoding": "base64"}})); sys.exit(0)
if repo and a[:2] == ["api", "--silent"] and "/contents/" in a[2]:  # a default-branch (main) file probe
    import subprocess
    if os.environ.get("FAKE_PROBE_ERROR"):
        print("gh: HTTP 502", file=sys.stderr); sys.exit(1)
    path = a[2].split("/contents/", 1)[1]
    if subprocess.run(["git", "-C", repo, "cat-file", "-e", "main:" + path]).returncode == 0:
        sys.exit(0)
print("gh: HTTP 404", file=sys.stderr); sys.exit(1)
"""

FAKE_AEC = f"""#!{sys.executable}
import os, shutil, sys
a = sys.argv[1:]
if a == ["update"]:
    sys.exit(0)
if a == ["install", "skill", "review-gate"]:
    dest = os.path.join(os.getcwd(), ".claude", "skills", "review-gate")
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(os.environ["FAKE_UPSTREAM_SKILL"], dest, ignore=shutil.ignore_patterns(".*", "__pycache__"))
    sys.exit(0)
print("unexpected aec call: " + " ".join(a), file=sys.stderr); sys.exit(2)
"""


def copy_skill(dest):
    shutil.copytree(SKILL, dest, ignore=shutil.ignore_patterns(".*", "__pycache__"))
    return Path(dest)


def skill_version(skill_dir):
    for line in (Path(skill_dir) / "SKILL.md").read_text().splitlines()[1:]:
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError("no version")


def restamp(skill_dir, version):
    """Rewrite the version in SKILL.md and hooks.json only (a metadata bump)."""
    current = skill_version(skill_dir)
    for name in ("SKILL.md", "hooks.json"):
        f = Path(skill_dir) / name
        f.write_text(f.read_text().replace(current, version, 1))


class Upstream:
    """A temp upstream skill (a copy of this one) published with its real digest, plus the env that serves it."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.skill = copy_skill(self.tmp / "upstream" / "review-gate")
        self.version = skill_version(self.skill)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, text in (("gh", FAKE_GH), ("aec", FAKE_AEC)):
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        (bin_dir / "python3").symlink_to(sys.executable)
        self.manifest = self.tmp / "manifest.json"
        self.publish()
        dead = "http://127.0.0.1:9"  # discard port: the anonymous read fails fast
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
                    "FAKE_MANIFEST": str(self.manifest), "FAKE_UPSTREAM_SKILL": str(self.skill),
                    "HTTPS_PROXY": dead, "https_proxy": dead, "NO_PROXY": "", "no_proxy": "",
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

    def publish(self, version=None, digest=None, raw=None):
        body = raw if raw is not None else json.dumps({"skills": {"review-gate": {
            "version": version or self.version, "contentDigest": digest or SHARED.dir_digest(self.skill)}}})
        self.manifest.write_text(body)

    def unreadable(self):
        self.manifest.unlink(missing_ok=True)
