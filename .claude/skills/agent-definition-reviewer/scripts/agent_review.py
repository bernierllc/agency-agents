#!/usr/bin/env python3
"""Deterministic half of agent-definition-reviewer (stdlib only).

Finds agent definitions (Markdown with `name` and `description` frontmatter),
says which need a review, stamps reviewed ones and reports the age of the
guidance cache. The review itself is done by the agent following SKILL.md.

  check [--staged | --since REF] [--all] [--paths-only] [PATH ...]
  stamp PATH ...
  cache [--checked [--changed]]

Exit codes: 0 nothing to do, 1 review or refresh needed, 2 usage or environment error.
"""
import argparse
import datetime
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
# frontmatter.py is a copy of claude-skills' scripts/frontmatter.py (YAML scalar, quoting and block-scalar rules):
# an installed skill cannot import the repo-level file. Loaded by path because `python3 -I` drops the script dir.
_spec = importlib.util.spec_from_file_location("agent_review_frontmatter", Path(__file__).resolve().parent / "frontmatter.py")
fm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fm)
CACHE = SKILL_DIR / "guidance" / "cache.md"
STALE_DAYS = 30
STAMP_PREFIX = "agent-guidance/"
STAMP_KEYS = ("reviewed_against", "reviewed_hash")
# Fields that tools rewrite (agency-agents add-metadata.py) or that carry no
# instructions. Editing only these is not a content change, so it never asks for a re-review.
# Not keys a file can write: lines before the first key; repeated keys; column-zero lines that are not keys.
PREAMBLE, DUPLICATES, STRAY = "\0preamble", "\0duplicates", "\0stray"
BOOKKEEPING = {"version", "author", "contributors", "source", "division", "color", "emoji", "vibe", *STAMP_KEYS}
# A top-level key: plain, 'single-quoted' or "double-quoted", then `:` and a space or end of line.
KEY_RE = re.compile(r"""^(?:"((?:[^"\\]|\\.)*)"|'((?:[^']|'')*)'|([A-Za-z0-9_][\w-]*))[ \t]*:(?:[ \t]+(.*))?$""")
VERSION_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\.(\d+))?$")  # cache version: YYYY-MM-DD, or YYYY-MM-DD.N for a same-day change
NEEDS_REVIEW_AT_COMMIT = {"unreviewed", "changed"}
IGNORE_FILE = ".agent-review-ignore"  # at the repo root: one glob per line, matched against repo-relative paths


def die(msg):
    print(f"agent-definition-reviewer: {msg}", file=sys.stderr)
    sys.exit(2)


def today():
    # AGENT_REVIEW_TODAY lets tests pin the date.
    return datetime.date.fromisoformat(os.environ.get("AGENT_REVIEW_TODAY") or datetime.date.today().isoformat())


def split_frontmatter(text):
    """Return (frontmatter lines, body) or None when the file has no frontmatter.

    Delimiters are `---` at column zero (an indented `---` inside a block scalar is content); a BOM and CRLF are allowed."""
    lines = [line.removesuffix("\r") for line in text.removeprefix("\ufeff").split("\n")]
    if lines[0].rstrip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return lines[1:i], "\n".join(lines[i + 1:])
    return None


def key_of(m):
    if m.group(1) is not None:
        return fm._ESCAPE.sub(fm._unescape, m.group(1))
    if m.group(2) is not None:
        return m.group(2).replace("''", "'")
    return m.group(3)


def parse_fields(fm_lines):
    """Top-level keys, each with every line up to the next column-zero key, exactly as written: the text after
    `key: `, then the following lines. No guessing where a value ends, so no line can fall outside its field."""
    fields, key, duplicates, stray = {PREAMBLE: [""]}, PREAMBLE, [], []
    for line in fm_lines:
        m = KEY_RE.match(line)
        if m:
            key = key_of(m)
            if key in fields:
                duplicates.append(key)
            fields[key] = [m.group(4) or ""]
            continue
        if line.strip() and line[:1] not in " \t#" and not (line == "-" or line.startswith("- ")):
            stray.append(line)  # e.g. an explicit `? key` / `: value` pair, which this reader does not model
        fields[key].append(line)
    if duplicates:  # YAML rejects these; read_agent raises them only if the file is an agent
        fields[DUPLICATES] = duplicates
    if stray:
        fields[STRAY] = stray
    return fields


def scalar(fields, key, source=None):
    """The YAML string value of `name` or `description`, whitespace collapsed ("" when absent). Strict: it must be
    one line (plain, 'single' or "double" quoted), a plain value folded onto indented lines, or a block scalar (`>` or `|`). Raises fm.FrontmatterError for a
    multi-line flow value, an unterminated quote, an escape YAML rejects, or a list, mapping, anchor, alias or tag."""
    if key not in fields:
        return ""
    value, *body = fields[key]
    value = value.strip()
    while body and (not body[-1].strip() or body[-1].startswith("#")):
        body.pop()  # trailing blank lines and column-zero comments are not part of the value
    where = f"{source + ': ' if source else ''}frontmatter key {key!r}"
    if fm._BLOCK.match(value):
        if any(line.startswith("#") for line in body):
            raise fm.FrontmatterError(f"{where}: a column-zero comment inside a block scalar")
    elif not value or (any(line.strip() and not line.lstrip().startswith("#") for line in body)
                       and (value[:1] in "\"'" or any(line.lstrip().startswith("#") for line in body))):
        # a plain value may fold onto indented lines; a quoted one may not, and a `#` line inside a folded plain
        # value is ambiguous. After a complete one-line value a `#` line is a comment.
        raise fm.FrontmatterError(f"{where}: write it on one line (quoted if needed), as indented plain lines, "
                                  "or as a > block scalar")
    elif value[:1] in "[{&*!%@`":
        raise fm.FrontmatterError(f"{where}: expected a string, found a flow collection, anchor, alias or tag")
    elif value[:1] in "\"'" and not (fm._SINGLE.match(value) or fm._DOUBLE.match(value)):
        raise fm.FrontmatterError(f"{where}: unterminated or malformed quoted value")
    try:
        parsed = fm.parse_frontmatter_text("---\nv: " + value + "\n" + "\n".join(body) + "\n---\n").get("v", "")
    except fm.FrontmatterError as exc:
        raise fm.FrontmatterError(f"{where}: {str(exc).split(': ', 1)[-1]}") from None
    return " ".join(parsed.split())


def scalar_or_empty(fields, key):
    try:
        return scalar(fields, key)
    except fm.FrontmatterError:
        return ""


EXPLICIT_AGENT_KEY = re.compile(r"""^\?\s*["']?(name|description)["']?\s*$""")


def read_agent(text, source=None):
    """Return (fields, body) when text is an agent definition (frontmatter with `name` and `description` keys),
    else None. Raises fm.FrontmatterError when it is one but its frontmatter is outside what this reader models."""
    parts = split_frontmatter(text)
    if parts is None:
        return None
    fields = parse_fields(parts[0])
    where = f"{source}: " if source else ""
    if "name" not in fields or "description" not in fields:
        if any(EXPLICIT_AGENT_KEY.match(line) for line in fields.get(STRAY, [])):
            raise fm.FrontmatterError(f"{where}`name` and `description` must be plain `key: value` lines, not explicit `?` keys")
        return None
    if DUPLICATES in fields:
        raise fm.FrontmatterError(f"{where}repeated frontmatter key(s): {', '.join(fields[DUPLICATES])}")
    if STRAY in fields:
        raise fm.FrontmatterError(f"{where}frontmatter line {fields[STRAY][0]!r} is not a `key: value` line, comment or "
                                  "list item (explicit `?` keys and unindented continuations are not supported)")
    if not scalar(fields, "name", source) or not scalar(fields, "description", source):
        raise fm.FrontmatterError(f"{where}`name` and `description` must not be empty")
    return fields, parts[1]


def read_agent_or_none(text):
    try:
        return read_agent(text) if text is not None else None
    except fm.FrontmatterError:
        return None


SCALAR_FIELDS = ("name", "description")  # compared by YAML value: add-metadata.py re-quotes and re-folds these


def content_hash(fields, body):
    """Every non-bookkeeping field exactly as written (`name` and `description` by YAML value), and the body exactly
    as written apart from blank lines before it, which agency-agents add-metadata.py rewrites."""
    content = {k: scalar(fields, k) if k in SCALAR_FIELDS else "\n".join(v)
               for k, v in fields.items() if k not in BOOKKEEPING and k not in (DUPLICATES, STRAY)}
    digest = hashlib.sha256(json.dumps([sorted(content.items()), body.lstrip("\n")], ensure_ascii=False).encode()).hexdigest()
    return "sha256:" + digest[:16]


def parse_version(text):
    m = VERSION_RE.match(text)
    if not m:
        return None
    try:
        return datetime.date.fromisoformat(m.group(1)), int(m.group(2) or 0)
    except ValueError:
        return None


def format_version(version):
    day, n = version
    return day.isoformat() + (f".{n}" if n else "")


def load_cache():
    if not CACHE.is_file():
        die(f"no guidance cache at {CACHE}")
    parts = split_frontmatter(CACHE.read_text(encoding="utf-8"))
    fields = parse_fields(parts[0]) if parts else {}
    version = parse_version(scalar_or_empty(fields, "version"))
    try:
        checked = datetime.date.fromisoformat(scalar_or_empty(fields, "checked"))
    except ValueError:
        checked = None
    if version is None or checked is None:
        die(f"{CACHE} needs `version: YYYY-MM-DD[.N]` and `checked: YYYY-MM-DD` in its frontmatter")
    age = (today() - checked).days
    return {"version": version, "checked": checked, "age_days": age, "stale": age >= STALE_DAYS}


def stamp_value(cache):
    return STAMP_PREFIX + format_version(cache["version"])


def status_of(fields, body, cache):
    against, recorded = scalar_or_empty(fields, "reviewed_against"), scalar_or_empty(fields, "reviewed_hash")
    if not against.startswith(STAMP_PREFIX) or not recorded:
        return "unreviewed"
    if recorded != content_hash(fields, body):
        return "changed"
    stamped = parse_version(against.removeprefix(STAMP_PREFIX))
    if stamped is None:
        return "unreviewed"
    # A stamp newer than this cache means the cache copy is behind; the definition itself is fine.
    return "outdated" if stamped < cache["version"] else "ok"


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        die(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def git_ok(*args):
    return subprocess.run(["git", *args], capture_output=True).returncode == 0


def repo_root():
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def blob(rev, path):
    """The file's bytes at `rev` ("" is the index), or None when it is not there."""
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def decode(data):
    """Text, or None for bytes that are not UTF-8 (such a file cannot be an agent definition)."""
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def merge_heads():
    f = Path(git("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD").strip())
    return f.read_text().split() if f.is_file() else []


def diffed_files(diff_args, rev, base, parents=()):
    """(path, text at rev, [prior texts]) for each added, copied, modified or renamed .md file in `git diff diff_args`.
    Priors are the file at base (None when added or there is no base) and in each extra merge parent."""
    # T: a symlink or submodule replaced by a regular file (or back) is a content change too
    toks = git("diff", "--name-status", "-M", "-z", "--diff-filter=ACMRT", *diff_args).split("\0")
    out, i = [], 0
    while i < len(toks) - 1:
        status = toks[i]
        if status[0] in "RC":
            old, new, i = toks[i + 1], toks[i + 2], i + 3
        else:
            old = new = toks[i + 1]
            i += 2
        if new.endswith(".md"):
            text = blob(rev, new)
            if text is None:
                die(f"cannot read {new} at {rev or 'the index'}")
            priors = [None if status[0] == "A" or base is None else decode(blob(base, old))] + [decode(blob(p, new)) for p in parents]
            out.append((new, text, priors))
    return out


def ls_md(*pathspecs):
    # git pathspec `*` crosses directories, so `dir/*.md` is every .md below dir.
    out = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--deduplicate", "--", *pathspecs)
    return [Path(p) for p in out.split("\0") if p]


def tree_files(paths, all_files, root):
    found = []
    if all_files:
        found = ls_md("*.md") if root else sorted(Path(".").rglob("*.md"))
    for p in map(Path, paths):
        if p.is_dir():
            found += ls_md(f"{p.as_posix().rstrip('/')}/*.md") if root else sorted(p.rglob("*.md"))
        elif p.is_file():
            found.append(p)
        else:
            die(f"no such file or directory: {p}")
    # a tracked file deleted in the working tree is still listed by ls-files: there is nothing to check
    return [(str(p), p.read_bytes(), []) for p in found if p.is_file()]


def parse_ignores(text):
    return [l.strip() for l in (text or "").splitlines() if l.strip() and not l.lstrip().startswith("#")]


def ignored(rel, patterns):
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def cmd_check(args):
    cache = load_cache()
    root = repo_root()
    diff_mode = bool(args.staged or args.since)
    if diff_mode and root is None:
        die("--staged and --since need a git repository")
    if args.staged:
        # The ignore list and the files are read from the index: what the commit will contain.
        has_head = git_ok("rev-parse", "-q", "--verify", "HEAD")
        # During a merge, a file identical to its version in any parent was reviewed (or not) there; a
        # conflict resolution matches no parent and is checked.
        files = diffed_files(["--cached", *(["HEAD"] if has_head else [])], "", "HEAD" if has_head else None, merge_heads())
        ignores = decode(blob("", IGNORE_FILE))
    elif args.since:
        base = git("merge-base", args.since, "HEAD").strip()
        files = diffed_files([base, "HEAD"], "HEAD", base)
        ignores = decode(blob("HEAD", IGNORE_FILE))
    elif args.paths or args.all:
        files = tree_files(args.paths, args.all, root)
        f = (root or Path(".")) / IGNORE_FILE
        ignores = f.read_text(encoding="utf-8") if f.is_file() else None
    else:
        die("check needs --staged, --since REF, --all or at least one PATH")
    patterns = parse_ignores(ignores)
    rows = []
    for path, text, priors in files:
        rel = path if diff_mode else Path(os.path.relpath(Path(path).resolve(), (root or Path.cwd()).resolve())).as_posix()
        if Path(path).name == "SKILL.md" or ignored(rel, patterns):
            continue
        prior_agents = [a for a in map(read_agent_or_none, priors) if a]
        content, problem, broken = decode(text), None, False
        try:
            agent = read_agent(content, path) if content is not None else None
        except fm.FrontmatterError as exc:  # it has `name` and `description` keys, so it is meant to be an agent
            agent, problem, broken = None, str(exc), True
        if not agent:
            if prior_agents and not broken:  # was an agent before this change: must not slip through as "not one"
                broken, problem = True, f"{path}: " + ("not UTF-8" if content is None else
                                                       "no longer parses as an agent definition (frontmatter delimiters, name, description)")
            if broken:
                print(f"agent-definition-reviewer: {problem}", file=sys.stderr)
                rows.append((path, "malformed"))
            elif content is None:
                print(f"agent-definition-reviewer: skipped {path}: not UTF-8, so not read as an agent definition", file=sys.stderr)
            continue
        status = status_of(*agent, cache)
        if status in NEEDS_REVIEW_AT_COMMIT and any(content_hash(*p) == content_hash(*agent) for p in prior_agents):
            continue  # only bookkeeping fields or the path changed (metadata script, rename, clean merge)
        rows.append((path, status))
    blocking = NEEDS_REVIEW_AT_COMMIT | {"malformed"} | (set() if diff_mode else {"outdated"})
    todo = [p for p, s in rows if s in blocking]
    if args.paths_only:
        print("\n".join(todo))
        return 1 if todo else 0
    out = sys.stderr if args.staged else sys.stdout
    for path, status in rows:
        if status != "ok" or not diff_mode:
            print(f"{status:<10} {path}", file=out)
    if not todo:
        if not diff_mode:
            print(f"{len(rows)} agent definition(s), all reviewed against {stamp_value(cache)}.", file=out)
        return 0
    print(f"\nagent-definition-reviewer: {len(todo)} agent definition(s) need a review against {stamp_value(cache)}.", file=out)
    if cache["stale"]:
        print(f"The guidance cache was last checked {cache['age_days']} days ago (limit {STALE_DAYS}): refresh it first (SKILL.md, Refresh).", file=out)
    print("Review them with the agent-definition-reviewer skill, which edits and stamps them, then stage the result.", file=out)
    return 1


def set_stamp(raw, value, digest):
    """Replace each stamp line where it is (or add it just before the closing ---), keeping the BOM, line endings
    and every other line in place, so no line moves to a different field. Comments on a stamp line are not kept:
    `stamp` owns those lines."""
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    lines = raw[len(bom):].split("\n")
    cr = "\r" if lines[0].endswith("\r") else ""
    end = next(i for i in range(1, len(lines)) if lines[i].removesuffix("\r").rstrip() == "---")
    new = {"reviewed_against": f"reviewed_against: {value}{cr}", "reviewed_hash": f"reviewed_hash: {digest}{cr}"}
    keep, skipping = [], False
    for line in lines[1:end]:
        bare = line.removesuffix("\r")
        m = KEY_RE.match(bare)
        if m:
            skipping = key_of(m) in STAMP_KEYS
            if skipping and key_of(m) in new:
                keep.append(new.pop(key_of(m)))  # in place: no other line changes field
                continue
        elif skipping and (not bare.strip() or bare[:1] not in " \t" or bare.strip().startswith("#")):
            skipping = False  # blank lines and comments after a stamp line are not part of its value
        if not skipping:
            keep.append(line)
    keep += new.values()  # a stamp line the file did not have goes just before the closing ---
    return bom + "\n".join([lines[0], *keep, *lines[end:]])


def cmd_stamp(args):
    cache = load_cache()
    if cache["stale"]:
        print(f"agent-definition-reviewer: the guidance cache was last checked {cache['age_days']} days ago; refresh it before stamping (SKILL.md, Refresh).", file=sys.stderr)
        return 1
    value = stamp_value(cache)
    for p in map(Path, args.paths):
        if not p.is_file():
            die(f"no such file: {p}")
        raw = p.read_bytes().decode("utf-8")  # bytes, so CRLF is not translated on the way in or out
        try:
            agent = read_agent(raw, str(p))
        except fm.FrontmatterError as exc:
            die(str(exc))
        if agent is None:
            die(f"{p} is not an agent definition (needs frontmatter with name and description)")
        digest = content_hash(*agent)
        stamped = set_stamp(raw, value, digest)
        after = read_agent_or_none(stamped)
        # never write a file the next check would read differently
        if not after or content_hash(*after) != digest or scalar_or_empty(after[0], "reviewed_against") != value or scalar_or_empty(after[0], "reviewed_hash") != digest:
            die(f"{p}: stamping would change how the file parses; not written")
        p.write_bytes(stamped.encode("utf-8"))
        print(f"stamped    {p} ({value}, {digest})")
    return 0


def cmd_cache(args):
    cache = load_cache()
    if args.changed and not args.checked:
        die("--changed goes with --checked")
    if args.checked:
        text = CACHE.read_text(encoding="utf-8")
        # a second change on the same day gets a .N suffix, so agents stamped earlier that day become outdated
        new = {"checked": today().isoformat()}
        if args.changed:
            day, n = cache["version"]
            base = max(day, today())  # a version dated ahead of the clock must still move forward
            new["version"] = format_version((base, n + 1 if day == base else 0))
        for key, val in new.items():
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {val}", text, count=1, flags=re.M)
            if n != 1:
                die(f"could not update `{key}` in {CACHE}")
        CACHE.write_text(text, encoding="utf-8")
        cache = load_cache()
    print(f"cache      {CACHE}")
    print(f"version    {cache['version']}  (agents are stamped {stamp_value(cache)})")
    print(f"checked    {cache['checked']}  ({cache['age_days']} days ago, limit {STALE_DAYS})")
    print(f"stale      {'yes: refresh before reviewing (SKILL.md, Refresh)' if cache['stale'] else 'no'}")
    return 1 if cache["stale"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="list agent definitions and their review status")
    mode = c.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="agent files whose content changed in the git index (pre-commit); only unreviewed or changed ones fail")
    mode.add_argument("--since", metavar="REF", help="agent files whose content changed since the merge base with REF (CI); only unreviewed or changed ones fail")
    c.add_argument("--all", action="store_true", help="every tracked or untracked, not ignored .md file in this repo (every .md below . outside git)")
    c.add_argument("--paths-only", action="store_true", help="print only the paths that need a review")
    c.add_argument("paths", nargs="*")
    s = sub.add_parser("stamp", help="record that these definitions were reviewed against the current cache")
    s.add_argument("paths", nargs="+")
    k = sub.add_parser("cache", help="show the guidance cache age, or record a refresh")
    k.add_argument("--checked", action="store_true", help="the sources were compared against the cache today")
    k.add_argument("--changed", action="store_true", help="and the guidance content changed (new version)")
    args = ap.parse_args(argv)
    return {"check": cmd_check, "stamp": cmd_stamp, "cache": cmd_cache}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
