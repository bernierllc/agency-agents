#!/usr/bin/env python3
"""add-metadata.py's rewrite must not change any agent's review content hash.

The agent-definition-reviewer hash covers every frontmatter field except bookkeeping fields, exactly as written. If
add-metadata.py reformatted a field it does not own, every pre-push metadata commit would mark reviewed agents
`changed`. This rewrites every agent definition in the repo (in memory) the way process_file does, including
changes to every owned field, and asserts the hash is unchanged.
"""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    return module


meta = load("add_metadata", ROOT / "scripts" / "add-metadata.py")
review = meta.review  # the vendored agent_review module add-metadata.py reads frontmatter with


def review_hash(text, rel):
    try:
        agent = review.read_agent(text, rel)
    except review.FrontmatterError as exc:
        return f"malformed: {exc}"  # a rewrite that breaks the frontmatter never matches a good hash
    return None if agent is None else review.content_hash(agent)


NEW_VALUES = dict(version="9.9.9", author="some one", contributors=["a-handle", 'Example "Q" Writer', 'O\'Neil "Q" Both'],
                  source="bernierllc/agency-agents", division="elsewhere")


def merged(old, new):
    """The values process_file would write: contributors only ever grow (old names are never dropped)."""
    out = dict(old, **new)
    if "contributors" in new and old.get("contributors"):
        out["contributors"] = sorted(set(old["contributors"]) | set(new["contributors"]))
    return out


def rewrite(text, new=NEW_VALUES):
    agent, old = meta.parse_front_matter(text)
    return meta.build_content(text, agent, old, merged(old, new))


def owned_values(text):
    return meta.parse_front_matter(text)[1]


def check_cases():
    """Frontmatter shapes add-metadata.py used to break (Codex review of #20), each checked for a kept hash, the
    owned values read back exactly, and nothing else in the file changed."""
    failures = []
    base = "name: N\ndescription: D\n"
    cases = {
        "quoted key after division": "---\n" + base + "division: x\n\"tools\": Read\n---\nbody\n",
        "quoted owned key": "---\n" + base + "'division': x\n---\nbody\n",
        "field named raw": "---\n" + base + "raw: keep me\nversion: 1.0.0\n---\nbody\n",
        "crlf": "---\r\n" + base.replace("\n", "\r\n") + "version: 1.0.0\r\n---\r\nbody\r\n",
        "opening delimiter with trailing spaces": "---  \n" + base + "---\nbody\n",
        "body without a blank line": "---\n" + base + "---\nbody\n",
        "comment introducing the next field": "---\n" + base + "division: x\n\n# tools the agent may use\ntools: Read\n"
                                              "---\nbody\n",
        # YAML locates keys, so the quoted line is part of the description and a real `version` key is added
        "owned key line inside a quoted description": "---\nname: N\ndescription: \"D\nversion: 1.0.0\nzz: y\"\n---\n",
    }
    for label, text in cases.items():
        out = rewrite(text)
        if review_hash(out, label) != review_hash(text, label):
            failures.append(f"case {label}: hash changed")
        if owned_values(out) != merged(owned_values(text), NEW_VALUES):
            failures.append(f"case {label}: owned values read back as {owned_values(out)}")
        kept = [line for line in text.split("\n") if not line.lstrip("'\"").startswith(meta.OWNED_FIELDS)
                and not line.startswith("  - ")]  # comment and blank lines included: they are never owned
        if [line for line in out.split("\n") if line in kept] != kept:
            failures.append(f"case {label}: a line it does not own changed")
    # lines after an owned value stay as written, even after a block scalar whose end YAML places past blank lines
    text = "---\n" + base + "division: >-\n  stale\n\n# tools the agent may use\ntools: Read\n---\nbody\n"
    out = rewrite(text, dict(division="engineering"))
    if "division: engineering\n\n# tools the agent may use\ntools: Read\n" not in out:
        failures.append(f"case comment after a block scalar: rewritten as {out!r}")
    # any shape: contributors come out as a two-space block list of quoted names
    shapes = {
        "flow contributors": ("contributors: [helper]\n", ["contributors:", '  - "helper"']),
        "unindented block list": ("contributors:\n- helper\n", ["contributors:", '  - "helper"']),
        "four-space block list": ("contributors:\n    - helper\n", ["contributors:", '  - "helper"']),
        "block scalar": ("division: >-\n  stale\n", ["division: engineering"]),
        "space before the colon": ("division : stale\n", ["division: engineering"]),
    }
    for label, (fields, expected) in shapes.items():
        text = "---\n" + base + fields + "---\nbody\n"
        want = dict(division="engineering") if "division" in fields else dict(contributors=["helper", "z"])
        if "contributors" in want:
            expected = expected + ['  - "z"']
        try:
            out = rewrite(text, want)
        except review.FrontmatterError as exc:
            failures.append(f"case {label}: {exc}")
            continue
        for line in expected:
            if line not in out.split("\n"):
                failures.append(f"case {label}: {line!r} missing from the rewrite")
        if owned_values(out) != {**owned_values(text), **want}:
            failures.append(f"case {label}: owned values read back as {owned_values(out)}")
    # a `#` anywhere in a changed owned value's lines is refused, never dropped or turned into a comment
    refused = {
        "key-line comment": ("division: stale # why\n", dict(division="engineering")),
        "comment on a contributor": ("contributors:\n  - helper # previous\n", dict(contributors=["z"])),
        "comment before a contributor": ("contributors:\n  - # release maintainer\n    \"bob\"\n", dict(contributors=["z"])),
        "comment inside a flow list": ("contributors: [helper,\n  other, # a\n  more]\n", dict(contributors=["z"])),
        "comment after a multi-line flow list": ("contributors: [alice,\n  bob] # maintainers\n", dict(contributors=["z"])),
        "block scalar text that looks like a comment": ("division: >-\n  # maintainers\n", dict(division="engineering")),
        "empty block scalar with a header comment last": ("division: >- # keep this note\n", dict(division="engineering")),
        "# inside a quoted value": ('version: "1 # not a comment"\n', dict(version="2.0.0")),
    }
    for label, (fields, want) in refused.items():
        try:
            out = rewrite("---\n" + base + fields + "---\nbody\n", want)
            failures.append(f"case {label}: rewritten as {out!r} instead of refused")
        except review.FrontmatterError:
            pass
    # a comment line after a block list (before the next key, or last) is kept, not part of the value
    for label, after in {"before the next key": "# tools the agent may use\ntools: Read\n", "last": "# end\n"}.items():
        text = "---\n" + base + "contributors:\n  - helper\n" + after + "---\nbody\n"
        try:
            out = rewrite(text, dict(contributors=["helper", "z"]))
            if 'contributors:\n  - "helper"\n  - "z"\n' + after not in out:
                failures.append(f"case comment after a block list {label}: rewritten as {out!r}")
        except review.FrontmatterError as exc:
            failures.append(f"case comment after a block list {label}: {exc}")
    # a name with `#` is written so that a later rewrite of it is not refused
    text = "---\n" + base + "---\nbody\n"
    try:
        once = rewrite(text, dict(contributors=["Jane # Smith"], author="a#b"))
        twice = rewrite(once, dict(contributors=["z"]))
        if owned_values(twice)["contributors"] != ["Jane # Smith", "z"] or owned_values(twice)["author"] != "a#b":
            failures.append(f"case # in a name: read back as {owned_values(twice)}")
    except review.FrontmatterError as exc:
        failures.append(f"case # in a name: {exc}")
    # an explicit `?` key is refused with a FrontmatterError, never a raw YAML error, in either layout
    for layout in ("?\n  division\n: stale\n", "? division\n: stale\n"):
        try:
            rewrite("---\n" + base + layout + "---\nbody\n", dict(division="engineering"))
            failures.append(f"case explicit key {layout!r}: rewritten")
        except review.FrontmatterError:
            pass
        except Exception as exc:  # noqa: BLE001 - the failure under test is a non-FrontmatterError escaping
            failures.append(f"case explicit key {layout!r}: {type(exc).__name__}: {exc}")
    # a bare `contributors:` (how this script once wrote an empty list) reads as no contributors and can be filled
    text = "---\n" + base + "contributors:\nversion: 1.0.0\n---\nbody\n"
    try:
        if owned_values(text).get("contributors") != []:
            failures.append(f"case bare contributors: read as {owned_values(text)}")
        out = rewrite(text, dict(contributors=["z"], version="1.0.1"))
        if 'contributors:\n  - "z"\nversion: 1.0.1\n' not in out:
            failures.append(f"case bare contributors: rewritten as {out!r}")
    except review.FrontmatterError as exc:
        failures.append(f"case bare contributors: {exc}")
    # an unchanged field with a comment is left alone
    text = "---\n" + base + "division: x # why\nversion: 1.0.0\n---\nbody\n"
    if "division: x # why" not in rewrite(text, dict(division="x", version="2.0.0")).split("\n"):
        failures.append("case unchanged commented field: rewritten")
    for label, text in {"duplicate owned key": "---\n" + base + "division: a\ndivision: b\n---\n",
                        "duplicate key": "---\n" + base + "tools: a\ntools: b\n---\n"}.items():
        try:
            meta.parse_front_matter(text)
            failures.append(f"case {label}: accepted")
        except review.FrontmatterError:
            pass
    # values YAML would read as something other than text are quoted, so they read back as written
    reserved = dict(version="1.0", author="No", contributors=["yes", "null", "~", "true"], source="null", division="1.0")
    text = "---\n" + base + "---\nbody\n"
    try:
        if owned_values(rewrite(text, reserved)) != reserved:
            failures.append("case reserved strings: read back changed")
    except review.FrontmatterError as exc:
        failures.append(f"case reserved strings: {exc}")
    # a plain number is the text as written: a digits-only handle keeps its leading zeroes, a short version its form
    text = ("---\n" + base + "author: 00123\ncontributors:\n  - 42\n  - 2020-12-01\n  - true\nversion: 1.0\n"
            "source: 2020-12-01\ndivision: stale\n---\nbody\n")
    try:
        want = dict(author="00123", contributors=["42", "2020-12-01", "true"], version="1.0", source="2020-12-01",
                    division="stale")
        if owned_values(text) != want:
            failures.append(f"case numeric handle: read as {owned_values(text)}")
        out = rewrite(text, dict(division="engineering"))
        if "author: 00123\ncontributors:\n  - 42\n  - 2020-12-01\n  - true\nversion: 1.0\nsource: 2020-12-01\ndivision: engineering\n" not in out:
            failures.append(f"case numeric handle: rewritten as {out!r}")
    except review.FrontmatterError as exc:
        failures.append(f"case numeric handle: {exc}")
    # flow frontmatter shares one line among its fields: refused with a FrontmatterError, never an IndexError or
    # another field's value
    for flow in ("{name: N, division: stale, description: D}", "{name: N, description: D, author: 00123}"):
        try:
            rewrite("---\n" + flow + "\n---\nbody\n", dict(division="engineering"))
            failures.append(f"case flow frontmatter {flow}: rewritten")
        except review.FrontmatterError:
            pass
        except Exception as exc:  # noqa: BLE001 - the failure under test is a non-FrontmatterError escaping
            failures.append(f"case flow frontmatter {flow}: {type(exc).__name__}: {exc}")
    flow = "---\n{name: N, description: D, author: 00123}\n---\n"
    try:  # a numeric field on a flow line is never read as another field's value
        failures.append(f"case flow numeric author: read as {owned_values(flow)}")
    except review.FrontmatterError:
        pass
    flow = "---\n{name: N,\n  author: 00123,\n  description: D}\n---\n"
    try:  # a flow mapping over several lines is refused too: its field lines are not `key: value` lines
        failures.append(f"case multi-line flow frontmatter: read as {owned_values(flow)}")
    except review.FrontmatterError:
        pass
    # a plain null spelling is the text as written; only an empty value is none
    text = "---\n" + base + "author: null\ncontributors: [null, 123]\nsource: ~\n---\nbody\n"
    try:
        want = dict(author="null", contributors=["null", "123"], source="~")
        if owned_values(text) != want:
            failures.append(f"case null spellings: read as {owned_values(text)}")
        if owned_values("---\n" + base + "contributors: null\n---\n") != dict(contributors=["null"]):
            failures.append("case scalar null contributors: read as an empty list")
    except review.FrontmatterError as exc:
        failures.append(f"case null spellings: {exc}")
    # frontmatter the reviewer refuses (anchors could tie an owned value to another field) is never rewritten
    for label, text in {"anchor on an owned value used elsewhere": "---\n" + base + "source: &s here\ntools: *s\n---\n",
                       "explicit key on a field it does not own": "---\n" + base + "? tools\n: Read\ndivision: x\n---\n"}.items():
        try:
            rewrite(text)
            failures.append(f"case {label}: rewritten")
        except review.FrontmatterError:
            pass
    return failures


def check_unicode_ignore():
    """On macOS with core.precomposeUnicode, an .agent-review-ignore entry excludes a file in either Unicode spelling,
    as the reviewer does: the scanner runs the reviewer's rule in this repository's git context."""
    if sys.platform != "darwin":
        return []
    import shutil
    import subprocess
    import unicodedata
    nfc = "caf\u00e9.md"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(ROOT / "scripts", root / "scripts")
        shutil.copytree(ROOT / ".claude/skills/agent-definition-reviewer", root / ".claude/skills/agent-definition-reviewer")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "core.precomposeUnicode", "true"], cwd=root, check=True)
        (root / "engineering").mkdir()
        (root / "engineering" / nfc).write_text("---\nname: N\ndescription: D\n---\n")
        (root / ".agent-review-ignore").write_text(unicodedata.normalize("NFD", "engineering/" + nfc) + "\n")
        code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('m', sys.argv[1]); "
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.is_agent_file(sys.argv[2]))")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(root / "scripts/add-metadata.py"),
                            str(root / "engineering" / nfc)], cwd=tempfile.gettempdir(), capture_output=True, text=True)
        if r.stdout.strip() != "False":
            return [f"unicode ignore: a decomposed ignore entry did not exclude the composed file: {r.stdout}{r.stderr}"]
    return []


def check_retry():
    """End to end in a scratch repo: the hook's run that rewrites metadata fails, a retry before the rewrite is
    committed fails too (the cursor would otherwise pass a commit without it), and one after the commit passes. A
    tracked name that is not UTF-8 does not crash the scan."""
    import shutil
    import subprocess
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="alice",
               GIT_AUTHOR_EMAIL="a@example.invalid", GIT_COMMITTER_NAME="alice", GIT_COMMITTER_EMAIL="a@example.invalid")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(ROOT / "scripts", root / "scripts")
        shutil.copytree(ROOT / ".claude/skills/agent-definition-reviewer", root / ".claude/skills/agent-definition-reviewer")
        git = lambda *a: subprocess.run(["git", *a], cwd=root, env=env, check=True, capture_output=True).stdout
        git("init", "-q")
        (root / "engineering").mkdir()
        # a version set: 1.0.0 is re-derived from history on each full scan (planned in plans/metadata-hook-and-attribution.md)
        (root / "engineering" / "engineering-x.md").write_text("---\nname: N\ndescription: D\nversion: 1.2.0\n---\nbody\n")
        git("add", "-A")
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=root, env=env, input=b"x\n",
                              check=True, capture_output=True).stdout.decode().strip()
        subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo", b"100644," + blob.encode() + b",scripts/\xff.md"],
                       cwd=root, env=env, check=True, capture_output=True)
        git("commit", "-qnm", "add agent")
        run = lambda: subprocess.run([sys.executable, "scripts/add-metadata.py", "--fail-on-write"], cwd=root, env=env,
                                     capture_output=True, text=True)
        first, retry = run(), run()
        git("commit", "-qnam", "metadata")
        after = run()
        cursor = (root / ".metadata-scan-cursor").read_text().strip() if (root / ".metadata-scan-cursor").exists() else ""
        head = git("rev-parse", "HEAD").decode().strip()
        failures = []
        if first.returncode != 1 or "engineering/engineering-x.md" not in first.stderr:
            failures.append(f"retry: first run exit {first.returncode}: {first.stderr}")
        if retry.returncode != 1 or "engineering/engineering-x.md" not in retry.stderr:
            failures.append(f"retry: a retry before committing exited {retry.returncode}: {retry.stdout}{retry.stderr}")
        if after.returncode != 0 or cursor != head:
            failures.append(f"retry: after committing exit {after.returncode}, cursor {cursor!r}: {after.stderr}")
        # a staged agent not in HEAD, with nothing to rewrite, is not part of the push: it does not stop it
        (root / ".metadata-scan-cursor").unlink()
        (root / "engineering" / "engineering-y.md").write_text(
            "---\nname: N\ndescription: D\n---\nbody\n")  # needs metadata: a scan of it would rewrite it
        before = (root / "engineering" / "engineering-y.md").read_text()
        git("add", "engineering/engineering-y.md")
        staged = run()
        if staged.returncode != 0 or (root / "engineering" / "engineering-y.md").read_text() != before:
            failures.append(f"retry: a staged agent outside HEAD was rewritten or stopped the push: {staged.stderr}")
        git("rm", "-qf", "--cached", "engineering/engineering-y.md")
        (root / "engineering" / "engineering-y.md").unlink()
        # a submodule (gitlink) or symlink in HEAD, replaced by a staged agent, is not a committed agent: never read
        sub_oid = git("rev-parse", "HEAD").decode().strip()
        git("update-index", "--add", "--cacheinfo", f"160000,{sub_oid},engineering/sub.md")
        link_oid = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=root, env=env, input=b"engineering-x.md",
                                  check=True, capture_output=True).stdout.decode().strip()
        git("update-index", "--add", "--cacheinfo", f"120000,{link_oid},engineering/link.md")
        git("commit", "-qnm", "a submodule and a symlink")
        for name in ("sub.md", "link.md"):
            git("rm", "-q", "--cached", f"engineering/{name}")
            (root / "engineering" / name).write_text(before)
            git("add", f"engineering/{name}")
        (root / ".metadata-scan-cursor").unlink(missing_ok=True)
        replaced = run()
        if replaced.returncode != 0:
            failures.append(f"retry: a staged agent over a committed submodule or symlink stopped the push: {replaced.stderr}")
        git("reset", "-q", "HEAD", "--", "engineering/sub.md", "engineering/link.md")
        for name in ("sub.md", "link.md"):
            (root / "engineering" / name).unlink()
        git("rm", "-q", "--cached", "engineering/sub.md", "engineering/link.md")
        git("commit", "-qnm", "drop them")
        # a committed Markdown file that is not UTF-8 is not an agent: neither a full nor an incremental scan crashes on it
        (root / ".metadata-scan-cursor").unlink(missing_ok=True)
        (root / "engineering" / "notes.md").write_bytes("# notes\n".encode("utf-16"))
        git("add", "engineering/notes.md")
        git("commit", "-qnm", "utf-16 notes")
        full = run()
        (root / "engineering" / "notes.md").write_bytes("# notes, more\n".encode("utf-16"))
        git("commit", "-qnam", "more notes")
        incremental = run()
        for kind, r in (("full", full), ("incremental", incremental)):
            if r.returncode != 0:
                failures.append(f"retry: the {kind} scan stopped on a UTF-16 Markdown file: {r.stdout}{r.stderr}")
        try:  # the hash sweep reads it as the hook does: not an agent
            if sweep([root / "engineering" / "notes.md"], root)[0]:
                failures.append("hash sweep: a UTF-16 note was read as an agent")
        except UnicodeDecodeError as exc:
            failures.append(f"hash sweep: a UTF-16 note crashed it: {exc}")
        # that note made a UTF-8 agent with no version: its UTF-16 history is no version of it, in either scan
        (root / "engineering" / "notes.md").write_text("---\nname: N\ndescription: D\n---\nbody\n")
        git("commit", "-qnam", "notes become an agent")
        for kind in ("incremental", "full"):
            if kind == "full":
                git("checkout", "--", "engineering/notes.md")
                (root / ".metadata-scan-cursor").unlink(missing_ok=True)
            r = run()
            if r.returncode != 1 or "Traceback" in r.stderr or "version:" not in (root / "engineering" / "notes.md").read_text():
                failures.append(f"retry: the {kind} scan of a UTF-16 note made an agent: exit {r.returncode}: {r.stderr}")
        git("commit", "-qnam", "metadata", "--allow-empty")
        # a UTF-8 agent saved once as UTF-16 and restored has one version: the round trip is no change
        trip = root / "engineering" / "engineering-trip.md"
        body = "---\nname: T\ndescription: D\n---\nbody\n"
        trip.write_text(body)
        git("add", str(trip))
        git("commit", "-qnm", "trip")
        trip.write_bytes(body.encode("utf-16"))
        git("commit", "-qnam", "fix: utf-16 save")
        trip.write_text(body)
        git("commit", "-qnam", "fix: utf-8 again")
        (root / ".metadata-scan-cursor").unlink(missing_ok=True)
        run()
        if "version: 1.0.0" not in trip.read_text():
            failures.append(f"version: a UTF-16 round trip counted as a change: {trip.read_text()!r}")
        git("commit", "-qnam", "metadata", "--allow-empty")
        # git configured to log in Latin-1: names and subjects are still read as UTF-8
        git("config", "i18n.logOutputEncoding", "ISO-8859-1")
        trip.write_text(trip.read_text() + "more\n")
        subprocess.run(["git", "commit", "-qnam", "feat: caf\u00e9"], cwd=root, check=True, capture_output=True,
                       env=dict(env, GIT_AUTHOR_NAME="Jos\u00e9", GIT_AUTHOR_EMAIL="j@example.invalid"))
        latin = run()
        git("config", "--unset", "i18n.logOutputEncoding")
        if "Traceback" in latin.stderr or "Jos\u00e9" not in trip.read_text():
            failures.append(f"encoding: a Latin-1 log garbled or crashed the scan: {latin.stderr} {trip.read_text()!r}")
        git("commit", "-qnam", "metadata", "--allow-empty")
        # what counts as a version: histories built first, then one scan derives every version
        long_body = "---\nname: H\ndescription: D\n---\n" + "".join(f"line {n}\n" for n in range(30))
        expect = {}
        sep = root / "engineering" / "engineering-sep.md"  # a U+2028 in a subject does not split the record
        sep.write_text(long_body)
        git("add", str(sep))
        git("commit", "-qnm", "sep")
        sep.write_text(long_body + "extra\n")
        git("commit", "-qnam", "chore feat: extra")
        expect[sep] = "1.1.0"
        link = root / "engineering" / "engineering-link.md"  # a symlink's target is no earlier version
        link.symlink_to("engineering-x.md")
        git("add", str(link))
        git("commit", "-qnm", "link")
        link.unlink()
        link.write_text(long_body)
        git("add", str(link))
        git("commit", "-qnm", "link made an agent")
        expect[link] = "1.0.0"
        empty = root / "engineering" / "engineering-empty.md"  # an empty file before the first text is no version;
        empty.write_text("")                                   # emptied later, it is one (a rewrite each way)
        git("add", str(empty))
        git("commit", "-qnm", "touch")
        empty.write_text(long_body)
        git("commit", "-qnam", "chore: fill")
        empty.write_text("")
        git("commit", "-qnam", "chore: truncate")
        empty.write_text(long_body)
        git("commit", "-qnam", "chore: restore")
        expect[empty] = "3.0.0"
        nodiff = root / "engineering" / "engineering-nodiff.md"  # `-diff` does not hide a rewrite from the count
        (root / ".gitattributes").write_text("engineering/engineering-nodiff.md -diff\n")
        nodiff.write_text(long_body)
        git("add", str(nodiff), ".gitattributes")
        git("commit", "-qnm", "nodiff")
        nodiff.write_text(long_body.replace("line", "row"))
        git("commit", "-qnam", "chore: update")
        expect[nodiff] = "2.0.0"
        signed = root / "engineering" / "engineering-signed.md"  # signature lines never enter the history read
        signed.write_text(long_body)
        git("add", str(signed))
        git("commit", "-qnm", "signed")
        signed.write_text(long_body.replace("line", "row"))
        key = root.parent / f"{root.name}-signing-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
        subprocess.run(["git", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-S", "-qnam",
                        "chore: update"], cwd=root, check=True, capture_output=True, env=env)
        expect[signed] = "2.0.0"
        # a repo that shows signatures in every log, and an order file that no longer exists
        git("config", "log.showSignature", "true")
        git("config", "diff.orderFile", str(root / "gone-order-file"))
        (root / ".metadata-scan-cursor").unlink(missing_ok=True)
        run()
        git("config", "--unset", "log.showSignature")
        git("config", "--unset", "diff.orderFile")
        for k in (key, key.with_name(key.name + ".pub")):
            k.unlink()
        for path, version in expect.items():
            if f"version: {version}" not in path.read_text():
                failures.append(f"version: {path.name} should derive {version}: {path.read_text()[:120]!r}")
        git("commit", "-qnam", "metadata", "--allow-empty")
        if sys.platform == "darwin":  # a name committed decomposed before precomposition was enabled is found in HEAD
            import unicodedata
            git("config", "core.precomposeUnicode", "false")
            nfd = unicodedata.normalize("NFD", "engineering/caf\u00e9.md")
            (root / nfd).write_text((root / "engineering" / "engineering-x.md").read_text())
            git("add", "-A")
            git("commit", "-qnm", "decomposed")
            git("config", "core.precomposeUnicode", "true")
            run()  # contributors and version settle for the new file
            git("commit", "-qnam", "metadata", "--allow-empty")
            (root / ".metadata-scan-cursor").unlink(missing_ok=True)
            spelled = run()
            if spelled.returncode != 0:
                failures.append(f"retry: a decomposed name with committed metadata stopped the push: {spelled.stderr}")
            # history under that name is found: a later edit by bob adds him to its contributors
            (root / nfd).write_text((root / nfd).read_text() + "more\n")
            subprocess.run(["git", "commit", "-qnam", "bob's edit"], cwd=root, check=True, capture_output=True,
                           env=dict(env, GIT_AUTHOR_NAME="bob", GIT_AUTHOR_EMAIL="b@example.invalid"))
            bob = run()
            if bob.returncode != 1 or '"bob"' not in (root / nfd).read_text():
                failures.append(f"retry: an edit by bob to a decomposed name did not add him: {bob.stdout}{bob.stderr}")
    return failures


def check_cursor():
    """A cursor naming a commit git no longer has runs a full scan, and a scan that writes files keeps the cursor."""
    failures, gone = [], "0" * 40
    saved = meta.CURSOR_FILE, meta.get_all_agent_files, meta.process_all, sys.argv
    with tempfile.TemporaryDirectory() as tmp:
        cursor = Path(tmp) / "cursor"
        meta.CURSOR_FILE, meta.get_all_agent_files, sys.argv = str(cursor), lambda: [], ["add-metadata.py"]
        try:
            cursor.write_text(gone + "\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                meta.main()
            if "running full scan" not in out.getvalue() or cursor.read_text().strip() != meta.get_head_sha():
                failures.append(f"pruned cursor: {out.getvalue()!r}, cursor {cursor.read_text().strip()}")
            cursor.write_text(gone + "\n")
            meta.process_all = lambda files, mode_of: (["engineering/x.md"], [])
            with contextlib.redirect_stdout(io.StringIO()):
                meta.main()
            if cursor.read_text().strip() != gone:
                failures.append("a scan that wrote files advanced the cursor")
            sys.argv = ["add-metadata.py", "--fail-on-write"]  # the pre-push hook's run: a rewrite fails it
            err = io.StringIO()
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    meta.main()
                failures.append("--fail-on-write exited 0 after writing")
            except SystemExit as exc:
                if not exc.code or "engineering/x.md" not in err.getvalue():
                    failures.append(f"--fail-on-write: exit {exc.code}, {err.getvalue()!r}")
            # one file rewritten, another refused: both lists reach the hook's stderr
            meta.process_all = lambda files, mode_of: (["engineering/x.md"], ["engineering/y.md: bad"])
            err = io.StringIO()
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    meta.main()
            except SystemExit:
                pass  # exit status checked by the hook; here only what it prints
            if "engineering/x.md" not in err.getvalue() or "engineering/y.md" not in err.getvalue():
                failures.append(f"mixed scan: stderr {err.getvalue()!r}")
        finally:
            meta.CURSOR_FILE, meta.get_all_agent_files, meta.process_all, sys.argv = saved
    return failures


def sweep(paths, root=ROOT):
    """(agents checked, rewrites refused, paths whose review hash a rewrite changes) over `paths`."""
    checked, refused, failures = 0, 0, []
    for path in paths:
        rel = str(Path(path).relative_to(root))
        text = meta.read_text(path)
        before = review_hash(text, rel) if text is not None else None  # not UTF-8: not an agent
        if before is None:
            continue
        checked += 1
        try:
            after = review_hash(rewrite(text), rel)
        except meta.review.FrontmatterError:
            refused += 1
            continue  # refused: add-metadata.py stops the scan and leaves the file as written, so its hash holds
        if after != before:
            failures.append(rel)
    return checked, refused, failures


def main():
    checked, refused, failures = sweep(meta.get_all_agent_files())  # what add-metadata.py --full would rewrite
    # the fixture case add-metadata.py used to break: a value continued onto indented lines, and a block list
    fixture = ("---\nname: \"Quoted: Name\"\ndescription: >\n  Folded text.\nmcpServers:\n  {github: {command: gh}}\n"
               "tools:\n  - Read\n  # a comment\n  - Grep\nversion: 1.0.0\n---\n\n    indented body\n")
    if review_hash(rewrite(fixture), "fixture") != review_hash(fixture, "fixture"):
        failures.append("fixture")
    failures += check_cases()
    failures += check_cursor()
    failures += check_retry()
    failures += check_unicode_ignore()
    for rel, want in {"engineering/engineering-x.md": True, "engineering/.private/x.md": False, ".claude/x.md": False,
                      "examples/x.md": False, "engineering/example-skill/SKILL.md": False}.items():
        if meta.is_agent_file(str(ROOT / rel)) != want:
            failures.append(f"is_agent_file({rel}) is not {want}")
    ignores = meta.review_ignores
    meta.review_ignores = lambda: ["docs/*.md"]
    try:
        if meta.is_agent_file(str(ROOT / "docs" / "x.md")):
            failures.append("a path in .agent-review-ignore is treated as an agent")
    finally:
        meta.review_ignores = ignores
    if checked - refused < 100:
        failures.append(f"only {checked - refused} of {checked} agent definitions rewritten; expected the repo's agents")
    if failures:
        print("add-metadata.py rewrite changes the review hash of:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    print(f"ok: add-metadata.py rewrite keeps the review hash of {checked} agent definitions and the fixture, and the frontmatter cases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
