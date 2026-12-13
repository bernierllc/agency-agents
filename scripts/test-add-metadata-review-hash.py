#!/usr/bin/env python3
"""add-metadata.py's rewrite must not change any agent's review content hash.

The agent-definition-reviewer hash covers every frontmatter field except bookkeeping fields, exactly as written. If
add-metadata.py reformatted a field it does not own, every pre-push metadata commit would mark reviewed agents
`changed`. This rewrites every agent definition in the repo (in memory) the way process_file does, including
changes to every owned field, and asserts the hash is unchanged.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    return module


meta = load("add_metadata", ROOT / "scripts" / "add-metadata.py")
review = load("agent_review", ROOT / ".claude" / "skills" / "agent-definition-reviewer" / "scripts" / "agent_review.py")


def review_hash(text, rel):
    try:
        agent = review.read_agent(text, rel)
    except review.fm.FrontmatterError as exc:
        return f"malformed: {exc}"  # a rewrite that breaks the frontmatter never matches a good hash
    return None if agent is None else review.content_hash(*agent)


def rewrite(text):
    fm, body, had_fm = meta.parse_front_matter(text)
    assert had_fm
    fm.update(version="9.9.9", author="someone", contributors=["a-handle", "b-handle"],
              source="bernierllc/agency-agents", division="elsewhere")
    return meta.build_front_matter(fm) + "\n\n" + body


def main():
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.md"], capture_output=True, text=True, check=True)
    checked, failures = 0, []
    for rel in tracked.stdout.split():
        text = (ROOT / rel).read_text(encoding="utf-8")
        before = review_hash(text, rel)
        if before is None:
            continue
        checked += 1
        after = review_hash(rewrite(text), rel)
        if after != before:
            failures.append(rel)
    # the fixture case add-metadata.py used to break: a value continued onto indented lines, and a block list
    fixture = ("---\nname: \"Quoted: Name\"\ndescription: >\n  Folded text.\nmcpServers:\n  {github: {command: gh}}\n"
               "tools:\n  - Read\n  # a comment\n  - Grep\nversion: 1.0.0\n---\n\n    indented body\n")
    if review_hash(rewrite(fixture), "fixture") != review_hash(fixture, "fixture"):
        failures.append("fixture")
    if checked < 100:
        failures.append(f"only {checked} agent definitions found; expected the repo's agents")
    if failures:
        print("add-metadata.py rewrite changes the review hash of:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    print(f"ok: add-metadata.py rewrite keeps the review hash of {checked} agent definitions and the fixture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
