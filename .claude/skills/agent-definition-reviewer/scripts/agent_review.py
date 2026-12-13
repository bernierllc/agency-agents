#!/usr/bin/env python3
"""Deterministic half of agent-definition-reviewer (stdlib plus vendored PyYAML).

Finds agent definitions (Markdown with `name` and `description` frontmatter),
says which need a review, stamps reviewed ones and reports the age of the
guidance cache. The review itself is done by the agent following SKILL.md.

  check [--staged | --since REF] [--all] [--paths-only [-z]] [PATH ...]
  stamp PATH ...
  cache [--checked [--changed]]

Exit codes: 0 nothing to do, 1 review or refresh needed, 2 usage or environment error.
"""
import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import re
import functools
import subprocess
import unicodedata
import sys
from pathlib import Path
from typing import NamedTuple

sys.dont_write_bytecode = True  # no __pycache__ in the installed skill tree, where `git add -A` would stage it
sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
import yaml  # noqa: E402  vendored PyYAML 6.0.2 (vendor/README.md), so the hook needs no pip install

SKILL_DIR = Path(__file__).resolve().parent.parent
CACHE = SKILL_DIR / "guidance" / "cache.md"
STALE_DAYS = 30
STAMP_PREFIX = "agent-guidance/"
STAMP_KEYS = ("reviewed_against", "reviewed_hash")
# Fields that tools rewrite (agency-agents add-metadata.py) or that carry no instructions. Editing only these is
# not a content change, so it never asks for a re-review.
BOOKKEEPING = {"version", "author", "contributors", "source", "division", "color", "emoji", "vibe", *STAMP_KEYS}
PREAMBLE = "\0preamble"  # lines before the first key
# Line breaks YAML counts that str.split("\n") does not; key positions come from the parser, so they must agree.
OTHER_LINE_BREAKS = re.compile(r"\r(?!$)|[\x85\u2028\u2029]")


LINK = object()  # stands in for a .md symlink's content: agent definitions must be regular files


class FrontmatterError(Exception):
    """An agent definition whose frontmatter cannot be read safely."""


class Agent(NamedTuple):
    fields: dict  # top-level key -> its lines exactly as written (line endings kept), PREAMBLE first
    body: str
    data: dict  # the frontmatter as YAML reads it


class _Loader(yaml.SafeLoader):
    """SafeLoader that rejects repeated keys (YAML forbids them; PyYAML would keep the last one silently)."""


_Loader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()}
_Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))


def _mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            raise FrontmatterError("merge keys (`<<`) are not supported in frontmatter")
        key = loader.construct_object(key_node, deep=True)
        try:
            if key in seen:
                raise FrontmatterError(f"repeated frontmatter key {key!r}")
            seen.add(key)
        except TypeError:
            pass  # an unhashable key; construct_mapping rejects it
    return loader.construct_mapping(node, deep=deep)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def check_subset(text):
    """Agent frontmatter is plain data. Anchors and aliases (shared, cyclic or exponentially expanding values) and
    explicit tags (sets, binary, ...) are refused rather than modelled; no agent definition needs them."""
    for event in yaml.parse(text, Loader=_Loader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise FrontmatterError("anchors and aliases (`&`, `*`) are not supported in frontmatter")
        if getattr(event, "tag", None) is not None:
            raise FrontmatterError(f"tags (`{event.tag}`) are not supported in frontmatter")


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
    """Return (frontmatter lines, body) exactly as written (line endings kept), or None without frontmatter.

    Delimiters are `---` at column zero (an indented `---` inside a block scalar is content); a BOM is allowed."""
    lines = text.removeprefix("\ufeff").split("\n")
    if lines[0].rstrip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return lines[1:i], "\n".join(lines[i + 1:])
    return None


def yaml_text(fm_lines):
    # every frontmatter line ends in a newline before `---`; without the last one a final block scalar reads differently
    return "".join(line + "\n" for line in fm_lines)


def load_yaml(fm_lines, where):
    text = yaml_text(fm_lines)
    try:
        if any(OTHER_LINE_BREAKS.search(line) for line in fm_lines):
            raise FrontmatterError("a line break other than LF or CRLF (bare CR, NEL, U+2028, U+2029)")
        check_subset(text)
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"{where}frontmatter is not valid YAML: {' '.join(str(exc).split())}") from exc
    except (ValueError, RecursionError) as exc:  # a scalar YAML cannot construct (2026-02-30), or nesting too deep
        raise FrontmatterError(f"{where}frontmatter cannot be read: {exc}") from exc
    except FrontmatterError as exc:
        raise FrontmatterError(f"{where}{exc}") from exc


def top_keys(fm_lines):
    """The top-level mapping's key nodes as YAML parses them (escapes decoded), or [] when it is not a mapping."""
    try:
        node = yaml.compose(yaml_text(fm_lines), Loader=_Loader)
    except (yaml.YAMLError, RecursionError):
        return []
    return [k for k, _ in node.value] if isinstance(node, yaml.MappingNode) else []


def parse_fields(fm_lines):
    """Top-level keys, each with the lines from its key to the next key, exactly as written (line endings kept).
    Where each key starts comes from the YAML parser, so text inside a value can never pass for a key."""
    fields, start = {PREAMBLE: None}, []
    for k in top_keys(fm_lines):
        if k.value in fields:
            raise FrontmatterError(f"two top-level keys are written {k.value!r}; give each key a distinct name")
        fields[k.value] = None
        start.append(k.start_mark.line)
    start.append(len(fm_lines))
    fields[PREAMBLE] = fm_lines[:start[0]]
    for i, key in enumerate(list(fields)[1:]):
        fields[key] = fm_lines[start[i]:start[i + 1]]  # empty for a later key on the same line (a flow mapping)
    return fields


def read_agent(text, source=None):
    """Return an Agent when text is an agent definition (frontmatter that YAML reads as a mapping with `name` and
    `description`), else None. Raises FrontmatterError when it is, or may be, one but cannot be read safely."""
    parts = split_frontmatter(text)
    if parts is None:
        return None
    where = f"{source}: " if source else ""
    # Frontmatter YAML cannot read is never "not an agent": keys can be spelled with escapes and an error can stop
    # the parser before them, so nothing about such text proves it is not one. A file that only looks like frontmatter
    # goes in .agent-review-ignore.
    data = load_yaml(parts[0], where)
    if not isinstance(data, dict) or "name" not in data or "description" not in data:
        return None
    for key in ("name", "description"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise FrontmatterError(f"{where}`{key}` must be non-empty text")
    return Agent(parse_fields(parts[0]), parts[1], data)


def read_agent_or_none(text):
    try:
        return read_agent(text) if text is not None else None
    except FrontmatterError:
        return None


def canonical(value):
    """A value as JSON-ready data that ignores mapping key order but keeps list order. Plain data only (check_subset):
    str, int, float, bool, None, dates, lists and dicts, so repr is stable; a mapping becomes a JSON object, which no
    list or scalar does."""
    if isinstance(value, dict):
        return {"map": sorted((repr(k), canonical(v)) for k, v in value.items())}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    return repr(value)


def content_hash(agent):
    """What a reviewer reviewed, as the tools that load the agent read it: every non-bookkeeping frontmatter value as
    YAML reads it (so quoting, folding, comments and key order do not count) and the body with CRLF read as LF (git
    may convert line endings between the working tree and a commit) and without the blank or whitespace-only lines
    before it (which agency-agents add-metadata.py rewrites). Mapping key order does not count at any depth."""
    body = re.sub(r"\A(?:[ \t]*\n)+", "", agent.body.replace("\r\n", "\n"))
    meaning = sorted((repr(k), canonical(v)) for k, v in agent.data.items() if k not in BOOKKEEPING)
    digest = hashlib.sha256(json.dumps([meaning, body], ensure_ascii=False).encode()).hexdigest()
    return "sha256:" + digest[:16]


def text_value(data, key):
    value = data.get(key)
    return value if isinstance(value, str) else ""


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
    try:
        data = load_yaml(parts[0], f"{CACHE}: ") if parts else None
    except FrontmatterError as exc:
        die(str(exc))
    data = data if isinstance(data, dict) else {}
    # YAML reads `2026-12-13` as a date and `2026-12-13.1` as text
    version = parse_version(str(data.get("version", "")))
    checked = data.get("checked")
    checked = checked if isinstance(checked, datetime.date) and not isinstance(checked, datetime.datetime) else None
    if version is None or checked is None:
        die(f"{CACHE} needs `version: YYYY-MM-DD[.N]` and `checked: YYYY-MM-DD` in its frontmatter")
    age = (today() - checked).days
    return {"version": version, "checked": checked, "age_days": age, "stale": age >= STALE_DAYS}


def stamp_value(cache):
    return STAMP_PREFIX + format_version(cache["version"])


def status_of(agent, cache):
    against, recorded = text_value(agent.data, "reviewed_against"), text_value(agent.data, "reviewed_hash")
    if not against.startswith(STAMP_PREFIX) or not recorded:
        return "unreviewed"
    if recorded != content_hash(agent):
        return "changed"
    stamped = parse_version(against.removeprefix(STAMP_PREFIX))
    if stamped is None:
        return "unreviewed"
    # A stamp newer than this cache means the cache copy is behind; the definition itself is fine.
    return "outdated" if stamped < cache["version"] else "ok"


GIT_CWD = None  # the repository root once repo_root() finds it: pathspecs and listings never depend on the caller's cwd


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, cwd=GIT_CWD)
    if r.returncode != 0:
        die(f"git {' '.join(args)} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode("utf-8", "surrogateescape")  # no newline translation: a path may hold a carriage return


def git_ok(*args):
    return subprocess.run(["git", *args], capture_output=True, cwd=GIT_CWD).returncode == 0


def repo_root():
    """The repository root (None outside git); every later git call runs there."""
    global GIT_CWD
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True)
    if r.returncode != 0:
        return None
    GIT_CWD = r.stdout.decode("utf-8", "surrogateescape").removesuffix("\n")  # bytes: a root may hold a carriage return
    return Path(GIT_CWD)


@functools.cache
def precomposed():
    """macOS with core.precomposeUnicode: git lists new names in Unicode NFC, while an older index entry and the disk
    may keep another form of the same name (APFS and HFS+ open either). Elsewhere the two forms are distinct names."""
    if sys.platform != "darwin" or GIT_CWD is None:
        return False
    r = subprocess.run(["git", "config", "--type=bool", "core.precomposeUnicode"], capture_output=True, cwd=GIT_CWD)
    return r.stdout.strip() == b"true"


def git_spelling(rel):
    return unicodedata.normalize("NFC", rel) if precomposed() else rel


def blob(oid):
    """An object's bytes (a symlink's are its target). By id, never by path: git precomposes a path it is given, so an
    entry committed decomposed could not be read by its own name."""
    r = subprocess.run(["git", "cat-file", "blob", oid], capture_output=True, cwd=GIT_CWD)
    if r.returncode != 0:
        die(f"git cat-file blob {oid} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


REGULAR = {"100644", "100755"}  # git modes of a regular file (120000 is a symlink, 160000 a submodule)


def modes(rev):
    """({path as git lists it: (git mode, object id)}, {git's spelling: [those paths]}) at `rev` ("" is the index,
    where an unmerged path is absent)."""
    entries, spelled = {}, {}
    for e in (git("ls-files", "-s", "-z") if rev == "" else git("ls-tree", "-r", "-z", rev)).split("\0"):
        if e:
            head, path = e.split("\t", 1)
            f = head.split()  # ls-files: mode oid stage; ls-tree: mode type oid
            if rev != "" or f[2] == "0":
                entries[path] = (f[0], f[1] if rev == "" else f[2])
                spelled.setdefault(git_spelling(path), []).append(path)
    return entries, spelled


def find(side, path):
    """The path's entry on a side of `modes()`: its own, else the one entry spelled the same (the name committed in
    the other Unicode form); None when there is neither, or two entries share that spelling (never guessed)."""
    entries, spelled = side
    if path in entries:
        return path
    same = spelled.get(git_spelling(path), [])
    return same[0] if len(same) == 1 else None


def decode(data):
    """Text, or None for bytes that are not UTF-8 (such a file cannot be an agent definition)."""
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def in_gemini(rel):
    """Under a `.gemini` directory, in the path or in the directory it is relative to: the repository root, or the
    working directory outside git (a checkout of `~/.gemini`, or `~/.gemini/agents` itself)."""
    here = GIT_CWD or os.getcwd()
    return any(part.lower() == ".gemini"
               for part in Path(rel).parts + Path(here).parts + Path(os.path.realpath(here)).parts)


def excluded(rel, patterns):
    """True when a repo-relative path is never an agent definition here (not .md, SKILL.md, .agent-review-ignore,
    .gemini): the rule for the old side of a rename, with the patterns of that side's revision."""
    return not rel.endswith(".md") or skipped(rel, patterns) or in_gemini(rel)


def repo_path(given, base):
    """The path relative to base (the repository root, or the current directory outside git) that a named path
    refers to. A `..` may only lead it (it then applies to the real current directory), so text and the OS agree. An absolute path may reach base through any name for it (`/tmp` for `/private/tmp`, or
    a link to the root). Dies when the path is outside base. Every rule applies to this path, and the file read or
    written is always base/<it>."""
    start = os.path.realpath(os.getcwd())
    parts = Path(given).parts
    named = [i for i, part in enumerate(parts) if part != ".."]
    if named and ".." in parts[named[0]:]:  # the OS applies `..` to a link's target, text to its parent: never guess
        die(f"{given}: `..` may only lead the path; name it without `..` after a directory")
    a = Path(os.path.normpath(os.path.join(start, given)))
    for i in range(1, len(a.parts) + 1):
        if os.path.realpath(Path(*a.parts[:i])) == str(base):  # the shortest prefix: a link inside base is never skipped
            rel = Path(*a.parts[i:])
            break
    else:
        die(f"{given} is outside {base}; name files inside the repository")
    # on a case-insensitive disk `.GEMINI` opens `.gemini`: the rules must see the name the disk has
    cur, spelled = base, []
    for i, part in enumerate(rel.parts):
        names = [] if cur.is_symlink() or not cur.is_dir() else os.listdir(cur)
        if names and part not in names:
            disk = [n for n in names if git_spelling(n) == git_spelling(part)] if precomposed() else []
            if len(disk) == 1:  # git lists this name composed; the disk keeps it as created
                part = disk[0]
            elif os.path.lexists(cur / part):
                die(f"{given}: {part} is spelled differently on disk; use its exact name")
            else:
                spelled += rel.parts[i:]
                break
        spelled.append(part)
        cur = cur / part
    return Path(*spelled).as_posix() if spelled else "."


def linked(rel, base, upto=None):
    """True when a component of base/rel (all of them, or the first `upto`) is a symlink."""
    parts = Path(rel).parts[:upto]
    return any(os.path.islink(base.joinpath(*parts[:i])) for i in range(1, len(parts) + 1))


def merge_heads():
    f = Path(git("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD").removesuffix("\n"))
    return f.read_text().split() if f.is_file() else []


def diffed_files(diff_args, rev, base, parents=()):
    """(path, bytes at rev or LINK for a symlink, [prior texts], path, [former texts]) for each .md file whose content
    changed in `git diff diff_args` (added, copied, modified or renamed) or that a changed ignore file stopped
    excluding. Priors are the file at base (None when added, there is no base, or the old path was excluded at base by
    base's own rules) and in each extra merge parent (likewise): an identical prior excuses a bookkeeping-only change.
    Former texts are the entries spelled the same in the other Unicode form on those sides that are gone from this
    side: they only make the check stricter (an agent there that no longer parses is malformed), never excuse it."""
    # T: a symlink or submodule replaced by a regular file (or back) is a content change too
    toks = git("diff", "--name-status", "-M", "-z", "--diff-filter=ACMRT", *diff_args).split("\0")
    entries, i = [], 0
    while i < len(toks) - 1:
        status = toks[i]
        if status[0] in "RC":
            old, new, i = toks[i + 1], toks[i + 2], i + 3
        else:
            old = new = toks[i + 1]
            i += 2
        if new.endswith(".md"):
            entries.append((new, old, status[0] == "A"))
    # an old side whose ignore file is invalid has no baseline: its files are checked as new (a repair commit passes)
    base_rules, parent_rules = (ignore_rules(base, False) if base else []), [ignore_rules(p, False) for p in parents]
    rules, here = ignore_rules(rev), modes(rev)
    base_modes, parent_modes = (modes(base) if base else ({}, {})), [modes(p) for p in parents]
    if base is not None and base_rules is not None and base_rules != rules:
        # unchanged files the ignore change stopped excluding: checked as new (prior() finds them excluded at base)
        changed = {new for new, _, _ in entries}
        entries += [(p, p, True) for p in sorted(here[0]) if p.endswith(".md") and p not in changed
                    and excluded(p, base_rules) and not excluded(p, rules)]

    def former(side, r_rules, path):
        """Texts of the entries on `side` spelled like `path` in the other Unicode form and gone from this side."""
        return [prior(side, r_rules, p) for p in side[1].get(git_spelling(path), ()) if p != path and p not in here[0]]

    def prior(side, r_rules, path):
        mode, oid = side[0].get(path, (None, None))
        # never checked as an agent on that side: not a regular file there, or excluded by that side's own rules
        if r_rules is None or mode not in REGULAR or excluded(path, r_rules):
            return None
        return decode(blob(oid))

    out = []
    for new, old, added in entries:
        mode, oid = here[0].get(new, (None, None))
        if skipped(new, rules) or mode == "160000":  # never read what is not checked (a submodule is no file)
            continue
        if in_gemini(new):
            out.append((new, None, [], new, []))  # noted, never read
            continue
        if oid is None:
            die(f"cannot read {new} at {rev or 'the index'}")
        text = LINK if mode == "120000" else blob(oid)
        priors = [None if added or base is None else prior(base_modes, base_rules, old)]
        priors += [prior(m, r, new) for m, r in zip(parent_modes, parent_rules)]
        formerly = former(base_modes, base_rules, new) if added and base is not None else []
        for m, r in zip(parent_modes, parent_rules):
            formerly += former(m, r, new) if new not in m[0] else []
        out.append((new, text, priors, new, formerly))
    return out


@functools.cache  # one listing per run: stamp selects each named path on its own
def listed():
    """{git's spelling: the path as git lists it} for every root-relative path git lists: tracked, or untracked and
    not git-ignored. One listing, matched by spelling, never a per-path pathspec: git precomposes a pathspec, so it
    misses an entry committed decomposed (before precomposition was enabled)."""
    out = git("ls-files", "-z", "--full-name", "--cached", "--others", "--exclude-standard", "--deduplicate", ":/")
    names = {}
    for p in out.split("\0"):
        if p:
            names.setdefault(git_spelling(p), p)  # a decomposed entry and its composed untracked twin are one file
    return names


def walk_md(top, base):
    """Outside git: .md files below top, relative to base. Linked directories are never entered."""
    return sorted(os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/")
                  for d, dirs, files in os.walk(top)
                  for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))] if f.endswith(".md"))


def select(paths, all_files, root, base):
    """Base-relative paths for --all and each named path, in order. A named path below a linked directory, or a named
    linked directory, is returned as is (classified as a link, never listed or opened); a named file git ignores is
    skipped, as --all skips it."""
    names = listed() if root else {}

    def below_ignored_link(rel):
        parts = Path(rel).parts
        link = next((i for i in range(1, len(parts)) if os.path.islink(base.joinpath(*parts[:i]))), None)
        return root and link is not None and git_spelling(Path(*parts[:link]).as_posix()) not in names

    md = [p for p in names.values() if p.endswith(".md")] if root else walk_md(os.getcwd(), base)
    rels = [r for r in md if not below_ignored_link(r)] if all_files else []
    for given in paths:
        rel = repo_path(given, base)
        p = base / rel
        if linked(rel, base, -1):  # below a link: git cannot list it, and it is never opened; git can list the link
            if below_ignored_link(rel):
                print(f"agent-definition-reviewer: skipped {given}: git-ignored", file=sys.stderr)
            else:
                rels.append(rel)
        elif p.is_dir() and not p.is_symlink():
            below = "" if rel == "." else git_spelling(rel) + "/"
            rels += [q for k, q in names.items() if k.startswith(below) and q.endswith(".md") and not below_ignored_link(q)] if root else walk_md(p, base)
        elif not os.path.lexists(p):
            die(f"no such file or directory: {given}")
        elif root and git_spelling(rel) not in names:  # exact: a pathspec also lists what is tracked below a link
            print(f"agent-definition-reviewer: skipped {given}: git-ignored", file=sys.stderr)
        else:
            rels.append(rel)
    return list(dict.fromkeys(rels))


def eligibility(rel, base, patterns):
    """Why a selected path is not read as an agent definition ("skipped", "gemini", "link", "missing"), or None. One
    order for check and stamp, decided before anything is opened."""
    if (not rel.endswith(".md") and not (base / rel).is_dir()) or skipped(rel, patterns):  # a named linked dir is a link
        return "skipped"
    if in_gemini(rel):
        return "gemini"
    if linked(rel, base):
        return "link"
    return None if (base / rel).is_file() else "missing"


def skipped(rel, patterns):
    """A path that is not an agent definition by name: a SKILL.md, or listed in .agent-review-ignore."""
    return Path(rel).name == "SKILL.md" or ignored(rel, patterns)


def ignore_rules(rev, strict=True):
    """The ignore patterns at `rev` ("" is the index). An entry there that is not a regular UTF-8 file dies, or with
    strict=False returns None (that side has no usable rules)."""
    entries, _ = modes(rev)
    mode, oid = entries.get(IGNORE_FILE, (None, None))
    where = rev or "the index"
    if (mode is not None and mode not in REGULAR) or any(p.startswith(IGNORE_FILE + "/") for p in entries):
        return bad_ignores(f"it is not a regular file at {where}", strict)
    return parse_ignores(blob(oid) if mode else None, where, strict)


def bad_ignores(why, strict):
    if strict:
        die(f"{IGNORE_FILE} must be a regular UTF-8 file ({why})")
    return None


def parse_ignores(data, where, strict=True):
    """Patterns from the file's bytes (None: no file). Only the exact name counts, so callers pass bytes they found
    under it."""
    try:
        text = (data or b"").decode("utf-8")
    except UnicodeDecodeError:
        return bad_ignores(f"it is not UTF-8 at {where}", strict)
    return [l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]


def ignored(rel, patterns):
    """By git's spelling of both sides, so a name and an ignore entry that differ only in Unicode form agree."""
    return any(fnmatch.fnmatch(git_spelling(rel), git_spelling(pat)) for pat in patterns)


def working_rules(base):
    f = base / IGNORE_FILE
    if IGNORE_FILE not in os.listdir(base):  # exact name: on a case-insensitive disk `.AGENT-REVIEW-IGNORE` opens as f
        return []
    if f.is_symlink() or not f.is_file():
        bad_ignores("it is not a regular file in the working tree", True)
    return parse_ignores(f.read_bytes(), "the working tree")


def cmd_check(args):
    cache = load_cache()
    root = repo_root()
    diff_mode = bool(args.staged or args.since)
    if diff_mode and root is None:
        die("--staged and --since need a git repository")
    if diff_mode and (args.paths or args.all):
        die("--staged and --since check what changed; they take no PATH or --all")
    if args.staged:
        # The ignore list and the files are read from the index: what the commit will contain.
        patterns = ignore_rules("")  # the index: what the commit will contain
        has_head = git_ok("rev-parse", "-q", "--verify", "HEAD")
        # During a merge, a file identical to its version in any parent was reviewed (or not) there; a
        # conflict resolution matches no parent and is checked.
        files = diffed_files(["--cached", *(["HEAD"] if has_head else [])], "", "HEAD" if has_head else None,
                             merge_heads())
    elif args.since:
        patterns = ignore_rules("HEAD")
        base = git("merge-base", args.since, "HEAD").strip()
        files = diffed_files([base, "HEAD"], "HEAD", base)
    elif args.paths or args.all:
        base = Path(os.path.realpath(root or os.getcwd()))
        patterns = working_rules(base)
        cwd, files = os.path.realpath(os.getcwd()), []
        for rel in select(args.paths, args.all, root, base):
            why, p, shown = eligibility(rel, base, patterns), base / rel, os.path.relpath(base / rel, cwd)
            if why in ("gemini", "link"):  # noted or reported below, never opened
                files.append((shown, None if why == "gemini" else LINK, [], rel, []))
            elif why is None:  # "missing": a tracked file deleted in the working tree has nothing to check
                files.append((shown, p.read_bytes(), [], rel, []))
    else:
        die("check needs --staged, --since REF, --all or at least one PATH")
    rows = []
    for path, text, priors, rel, formerly in files:
        if skipped(rel, patterns):
            continue
        if in_gemini(rel):
            print(f"agent-definition-reviewer: skipped {path}: Gemini CLI rejects frontmatter keys it does not know, "
                  "so it cannot carry a stamp", file=sys.stderr)
            continue
        if text is LINK:
            print(f"agent-definition-reviewer: {path}: a symlink or inside a symlinked directory; agent definitions must "
                  f"be regular files (list it in "
                  f"{IGNORE_FILE} if it is not one)", file=sys.stderr)
            rows.append((path, "malformed"))
            continue
        prior_agents = [a for a in map(read_agent_or_none, priors) if a]
        content, problem, broken = decode(text), None, False
        try:
            agent = read_agent(content, path) if content is not None else None
        except FrontmatterError as exc:  # it has `name` and `description` keys, so it is meant to be an agent
            agent, problem, broken = None, str(exc), True
        if not agent:
            was = prior_agents or any(map(read_agent_or_none, formerly))
            if was and not broken:  # was an agent before this change: must not slip through as "not one"
                broken, problem = True, f"{path}: " + ("not UTF-8" if content is None else
                                                       "no longer parses as an agent definition (frontmatter delimiters, name, description)")
            if broken:
                print(f"agent-definition-reviewer: {problem}", file=sys.stderr)
                rows.append((path, "malformed"))
            elif content is None:
                print(f"agent-definition-reviewer: skipped {path}: not UTF-8, so not read as an agent definition", file=sys.stderr)
            continue
        status = status_of(agent, cache)
        if status in NEEDS_REVIEW_AT_COMMIT and any(content_hash(p) == content_hash(agent) for p in prior_agents):
            continue  # only bookkeeping fields or the path changed (metadata script, rename, clean merge)
        rows.append((path, status))
    blocking = NEEDS_REVIEW_AT_COMMIT | {"malformed"} | (set() if diff_mode else {"outdated"})
    todo = [p for p, s in rows if s in blocking]
    if args.paths_only:
        if args.null:  # bytes, so no stream encoding can split or refuse a record
            sys.stdout.flush()
            sys.stdout.buffer.write(b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in todo))
        else:
            sys.stdout.write("".join(p + "\n" for p in todo))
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


def set_stamp(raw, agent, value, digest):
    """Replace each stamp key line where YAML found it (or add it just before the closing ---), keeping the BOM, line
    endings and every other line. cmd_stamp re-reads the result and refuses it unless only the stamp changed, so a
    stamp value that runs onto more lines is never written over."""
    bom = "\ufeff" if raw.startswith("\ufeff") else ""
    lines = raw[len(bom):].split("\n")
    cr = "\r" if lines[0].endswith("\r") else ""
    end = next(i for i in range(1, len(lines)) if lines[i].rstrip() == "---")
    keys = top_keys(lines[1:end])
    # YAML allows a uniformly indented top-level mapping; the first key line's indent (not the key's column: `? name`)
    first = lines[1 + keys[0].start_mark.line] if keys else ""
    pad = first[:len(first) - len(first.lstrip(" "))]
    new = {"reviewed_against": f"{pad}reviewed_against: {value}{cr}", "reviewed_hash": f"{pad}reviewed_hash: {digest}{cr}"}
    keep = []
    for key, field in agent.fields.items():
        keep += [new.pop(key), *field[1:]] if key in new and field else field
    keep += new.values()
    return bom + "\n".join([lines[0], *keep, *lines[end:]])


def cmd_stamp(args):
    root = repo_root()
    base = Path(os.path.realpath(root or os.getcwd()))
    patterns = working_rules(base)  # a bad ignore file is a usage error, before the cache says anything
    cache = load_cache()
    if cache["stale"]:
        print(f"agent-definition-reviewer: the guidance cache was last checked {cache['age_days']} days ago; refresh it before stamping (SKILL.md, Refresh).", file=sys.stderr)
        return 1
    value = stamp_value(cache)
    for given in args.paths:
        rel = repo_path(given, base)
        p = base / rel  # always the path the rules were applied to: nothing left for the OS to resolve
        if p.is_dir() and not linked(rel, base):
            die(f"{given} is a directory; stamp files")
        if not select([given], False, root, base):  # the same selection check uses
            die(f"{given} is git-ignored, so it is not checked as an agent definition")
        why = eligibility(rel, base, patterns)
        if why:
            die({"skipped": f"{given} is not an agent definition here (not .md, a SKILL.md, or listed in {IGNORE_FILE})",
                 "gemini": f"{given}: Gemini CLI rejects frontmatter keys it does not know, so it cannot carry a stamp",
                 "link": f"{given} is a symlink or inside a symlinked directory; stamp the file itself",
                 "missing": f"no such file: {given}"}[why])
        raw = decode(p.read_bytes())  # bytes, so CRLF is not translated on the way in or out
        if raw is None:
            die(f"{given} is not UTF-8, so it is not read as an agent definition")
        try:
            agent = read_agent(raw, given)
        except FrontmatterError as exc:
            die(str(exc))
        if agent is None:
            die(f"{given} is not an agent definition (needs frontmatter with name and description)")
        digest = content_hash(agent)
        stamped = set_stamp(raw, agent, value, digest)
        after = read_agent_or_none(stamped)
        unstamped = {k: v for k, v in agent.data.items() if k not in STAMP_KEYS}
        # never write a file the next check would read differently, or that changes anything but the stamp
        if (not after or content_hash(after) != digest or after.data.get("reviewed_against") != value
                or after.data.get("reviewed_hash") != digest
                or {k: v for k, v in after.data.items() if k not in STAMP_KEYS} != unstamped):
            die(f"{given}: stamping would change more than the stamp (a stamp value on several lines, a flow "
                f"mapping, a key spelled twice, or a YAML document end `...`); fix the frontmatter by hand, then stamp")
        p.write_bytes(stamped.encode("utf-8"))
        print(f"stamped    {given} ({value}, {digest})")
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
    print(f"version    {format_version(cache['version'])}  (agents are stamped {stamp_value(cache)})")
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
    c.add_argument("-z", dest="null", action="store_true", help="with --paths-only, end each path with NUL, not a newline")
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
