#!/usr/bin/env python3
"""Add metadata front matter to all agent .md files.

Adds author, contributors, version, source, and division fields
to the YAML front matter of each agent file.

Supports incremental scanning via a cursor file (.metadata-scan-cursor)
that stores the last scanned commit SHA. On subsequent runs, only files
changed since that commit are re-processed for contributor updates.

Usage:
    python3 scripts/add-metadata.py           # incremental (default)
    python3 scripts/add-metadata.py --full     # full rescan from scratch
"""

import os
import re
import stat
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURSOR_FILE = os.path.join(REPO_ROOT, '.metadata-scan-cursor')

SKIP_DIRS = {'examples', 'strategy', 'integrations', '.github', 'scripts'}
SKIP_FILES = {'README.md', 'CLAUDE.md', 'SECURITY.md', 'CONTRIBUTING.md', 'CONTRIBUTING_zh-CN.md', 'LICENSE', 'EXECUTIVE-BRIEF.md', 'QUICKSTART.md'}

# GitHub username mapping (git name -> GitHub handle where known)

GITHUB_HANDLES = {
    'Michael Sitarzewski': 'msitarzewski',
    'Matt Bernier': 'mattbernier',
    'Claude': 'anthropic-claude',
    'ryuketsukami': 'ryuketsukami',
    'jiangnan': 'jiangnan',
    'KienBM ubuntu': 'KienBM',
    'Toni Defez': 'ToniDefez',
    'John Williams': 'JohnWilliams',
    'heyrich': 'heyrich',
    'Saravi': 'Saravi',
    'Spencer Poisseroux': 'SpencerPoisseroux',
    'DKFuH': 'DKFuH',
    'PamvInf': 'PamvInf',
    'Rovey': 'Rovey',
    'GaelicThunder': 'GaelicThunder',
    'Sebastien Tang': 'SebastienTang',
    'Travis Sanford': 'TravisSanford',
    'Benji': 'Benji',
    'sam123': 'sam123',
    'hobostay': 'hobostay',
    'Subhodip': 'Subhodip',
    'Meghan': 'MeghanBao',
    'dreynow': 'dreynow',
    'knuckles-stack': 'knuckles-stack',
    'nameforyou': 'nameforyou',
    'bkblocksolutions-rgb': 'bkblocksolutions-rgb',
    'Shiven Garia': 'Shiven0504',
    'itlasso-drupal11': 'itlasso',
    'Aryan Verma': 'AryanVerma',
    'Rachamim Kennard': 'RachamimKennard',
    'Fayzan Malik': 'FayzanMalik',
    'José A. Cordón': 'JoseACordón',
    'Aditya-Ranjan1234': 'Aditya-Ranjan1234',
    'JosephChomboM': 'JosephChomboM',
    'BitmanAlan': 'BitmanAlan',
    'Javier Garcia Air': 'JavierGarciaAir',
    'juancarlos.cavero': 'juancarlos-cavero',
    'Mihajlo [Misa] Nikolic': 'MihajloNikolic',
    '4shil': '4shil',
}


# ---------------------------------------------------------------------------
# Cursor file helpers
# ---------------------------------------------------------------------------

def read_cursor():
    """Read the last scanned commit SHA from the cursor file."""
    if os.path.exists(CURSOR_FILE):
        with open(CURSOR_FILE, 'r') as f:
            sha = f.read().strip()
            if sha:
                return sha
    return None


def write_cursor(sha):
    """Write the current HEAD SHA to the cursor file."""
    with open(CURSOR_FILE, 'w') as f:
        f.write(sha + '\n')


def get_head_sha():
    """Get the current HEAD commit SHA."""
    result = subprocess.run(
        ['git', 'rev-parse', 'HEAD'],
        capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    return result.stdout.strip()


def git_paths(*args):
    """Paths from a git command run with -z: split on NUL only, so spaces and non-ASCII names come through as is."""
    out = subprocess.run(['git', *args], capture_output=True, cwd=REPO_ROOT, check=True).stdout
    return [p.decode('utf-8', 'surrogateescape') for p in out.split(b'\0') if p]


def committed_regular_md():
    """{.md path: object id} for regular files in HEAD, the commit a push sends: a staged-only file is not part of it,
    and a symlink or submodule there is never opened, so a scan cannot rewrite a link's target."""
    entries, _ = review.modes('HEAD')
    return {p: oid for p, (mode, oid) in entries.items() if p.endswith('.md') and mode in review.REGULAR}


def agent_files(paths):
    regular = committed_regular_md()
    full = (os.path.join(REPO_ROOT, p) for p in paths if p in regular)
    # isfile: tracked but deleted in the working tree is skipped; a link in any component (a file replaced by one, or
    # a directory link) would send the write outside the tracked file
    return sorted(f for f in full if is_agent_file(f) and os.path.isfile(f)
                  and not review.linked(os.path.relpath(f, REPO_ROOT), review.Path(REPO_ROOT)))


def get_changed_agent_files(since_sha):
    """Agent .md files changed since the given commit."""
    return agent_files(git_paths('diff', '--name-only', '-z', since_sha, 'HEAD', '--', '*.md'))


def get_new_agent_files(since_sha):
    """Agent .md files added since the given commit."""
    return agent_files(git_paths('diff', '--name-only', '-z', '--diff-filter=A', since_sha, 'HEAD', '--', '*.md'))


# ---------------------------------------------------------------------------
# Agent file identification
# ---------------------------------------------------------------------------

def is_agent_file(filepath):
    """Check if a file is an agent .md file (not a doc/config file)."""
    if not filepath.endswith('.md'):
        return False
    rel = os.path.relpath(filepath, REPO_ROOT)
    fname = os.path.basename(filepath)
    if fname in SKIP_FILES:
        return False
    parts = rel.split(os.sep)
    return (parts[0] not in SKIP_DIRS and not any(p.startswith('.') for p in parts[:-1])
            and not review.excluded('/'.join(parts), review_ignores()))  # the reviewer's one rule: SKILL.md, ignored, .gemini


def review_ignores():
    """The agent-definition-reviewer's ignore globs: a path it does not treat as an agent is not one here either."""
    return review.working_rules(review.Path(REPO_ROOT))


def get_all_agent_files():
    """Every committed agent .md file (is_agent_file skips docs, dot-directories and what the reviewer excludes)."""
    return agent_files(committed_regular_md())


# ---------------------------------------------------------------------------
# Git metadata helpers
# ---------------------------------------------------------------------------

def tree_path(filepath):
    """A scanned file's path as HEAD's tree spells it (scanned files come from that tree)."""
    return os.path.relpath(filepath, REPO_ROOT).replace(os.sep, '/')


def git_exact(*argv):
    """stdout (bytes) of a git command naming a scanned file by its exact tree path: git would otherwise precompose a
    name committed decomposed, or read glob characters in it, and miss its history. A `diff.orderFile` that no longer
    exists would fail every log and diff, so none is read (the order of a one-file diff never matters)."""
    r = subprocess.run(['git', '--literal-pathspecs', '-c', 'core.precomposeUnicode=false', '-c', 'diff.orderFile=/dev/null',
                        *argv],
                       capture_output=True, cwd=REPO_ROOT)
    if r.returncode != 0:  # a version or contributor list read from a failed command would be quietly wrong
        sys.exit(f"add-metadata: git {' '.join(argv)} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def git_log(filepath, *args):
    """`git log <args>` output for one scanned file, in UTF-8 whatever `i18n.logOutputEncoding` says, and without the
    signature lines `log.showSignature` would mix into it."""
    return git_exact('log', '--encoding=UTF-8', '--no-show-signature', *args, '--',
                     tree_path(filepath)).decode('utf-8', 'replace')


def get_original_author(filepath):
    """Get the original author of a file from git log."""
    authors = git_log(filepath, '--diff-filter=A', '--format=%an').strip().split('\n')
    return authors[-1] if authors and authors[-1] else 'Unknown'


def get_all_contributors(filepath):
    """Get all unique contributors to a file."""
    names = git_log(filepath, '--format=%an').strip().split('\n')
    seen = set()
    unique = []
    for name in names:
        name = name.strip()
        if name and name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def get_contributors_since(filepath, since_sha):
    """Get contributors to a file since a given commit."""
    names = git_log(filepath, f'{since_sha}..HEAD', '--format=%an').strip().split('\n')
    seen = set()
    unique = []
    for name in names:
        name = name.strip()
        if name and name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def derive_version_from_history(filepath):
    """Derive a semver version by analyzing the git history of a file.

    Strategy:
    - Start at 1.0.0 (the initial commit that created the file)
    - For each subsequent commit, look at the diff size:
      - Large rewrites (>60% of file changed) = major bump
      - Medium changes (new sections, significant additions) = minor bump
      - Small changes (typos, formatting, tweaks) = patch bump
    - Commit messages with conventional commit prefixes are also considered:
      - 'feat' or 'add' in subject = minor
      - 'fix', 'chore', 'docs', 'style' = patch
      - 'rewrite', 'refactor' with large diff = major
    """
    rel = tree_path(filepath)
    # The file's versions, oldest first: each distinct UTF-8 text it had as a regular file. A snapshot that is absent
    # (deleted), not a regular file (a symlink's blob is its target) or not UTF-8 (a note that later became an agent, an
    # editor's UTF-16 save) is no version of an agent, nor is an empty file before the first text; a commit that leaves
    # the text as it was (say, back from such a snapshot) is no change. Records split on NUL: a subject may hold U+2028.
    versions = []
    for record in git_log(filepath, '-z', '--reverse', '--format=%H %s').split('\0'):
        sha, _, subject = record.partition(' ')
        if not sha:  # after the last record
            continue
        entry = git_exact('ls-tree', '-z', sha, '--', rel).decode('utf-8', 'replace')  # "<mode> <type> <oid>\t<path>"
        mode, _, oid = entry.split('\t', 1)[0].partition(' blob ')
        if mode not in review.REGULAR:
            continue
        text = review.decode(review.blob(oid))
        if text is not None and (text or versions) and (not versions or text != versions[-1][3]):
            versions.append((sha, oid, subject.lower(), text))

    major, minor, patch = 1, 0, 0

    for (_, prev_oid, _, prev), (sha, oid, subject, _) in zip(versions, versions[1:]):
        # blob to blob as text: no diff attribute (`-diff`) or textconv driver changes the count
        stat_line = git_exact('diff', '--numstat', '--text', '--no-textconv', '--no-ext-diff', prev_oid, oid, '--').decode('utf-8', 'replace').strip()
        added, deleted = 0, 0
        if stat_line:
            parts = stat_line.split('\t')
            if len(parts) >= 2:
                try:
                    added = int(parts[0]) if parts[0] != '-' else 0
                    deleted = int(parts[1]) if parts[1] != '-' else 0
                except ValueError:
                    pass

        total_changed = added + deleted
        change_ratio = total_changed / max(len(prev.split('\n')), 1)

        # Classify the change
        if change_ratio > 0.6 or ('rewrite' in subject or 'rename' in subject and total_changed > 50):
            major += 1
            minor = 0
            patch = 0
        elif (total_changed > 20 or change_ratio > 0.15 or
              any(kw in subject for kw in ['feat', 'add', 'enhance', 'new'])):
            minor += 1
            patch = 0
        else:
            patch += 1

    return f'{major}.{minor}.{patch}'


def get_division(filepath):
    """Derive the division/category from the file path."""
    rel = os.path.relpath(filepath, REPO_ROOT)
    parts = rel.split(os.sep)
    if len(parts) == 1:
        return 'root'
    return parts[0]


def get_source(filepath, author):
    """Determine the source: upstream, fork, or community."""
    if author == 'Matt Bernier':
        return 'bernierllc/agency-agents'
    return 'msitarzewski/agency-agents'


def to_github_handle(name):
    """Convert a git author name to a GitHub handle if known."""
    return GITHUB_HANDLES.get(name, name)


# ---------------------------------------------------------------------------
# Front matter parsing and building
# ---------------------------------------------------------------------------

# The agent-definition-reviewer reads frontmatter for review hashes; reading it the same way here means this script
# never disagrees with the reviewer about where a field starts or ends, which lines it owns, or what is malformed.
sys.path.insert(0, os.path.join(REPO_ROOT, '.claude', 'skills', 'agent-definition-reviewer', 'scripts'))
import agent_review as review  # noqa: E402

review.GIT_CWD = REPO_ROOT  # the reviewer's git context: its exclusion rule reads this repo's core.precomposeUnicode

OWNED_FIELDS = ('version', 'author', 'contributors', 'source', 'division')


def yaml_scalar(text, plain=True):
    """Write text as a one-line YAML scalar that reads back as this string; PyYAML picks the style (plain only when
    unambiguous). plain=False always quotes."""
    style = '"' if '#' in text or not plain else None
    out = review.yaml.safe_dump(text, default_style=style, width=float('inf'), allow_unicode=True)
    out = out[:-len('\n...\n')] if out.endswith('\n...\n') else out[:-1]
    out = out.replace('#', '\\x23')  # only ever inside double quotes, where it is an escape
    if '\n' in out or re.search(r'[\x00-\x1f\x7f]', text):
        raise review.FrontmatterError(f"cannot write {text!r} as a one-line frontmatter value")
    return out


def parse_front_matter(content):
    """Return (agent, values) for an agent definition, else None. `agent` is what the reviewer read (raw field lines
    and parsed data); `values` holds the fields this script owns as YAML reads them, contributors as a list. Raises
    review.FrontmatterError when the reviewer calls the file malformed or an owned value is not text, so nothing is
    rewritten from a guess."""
    agent = review.read_agent(content)
    if agent is None:
        return None
    values, nodes = {}, owned_nodes(agent)
    for key in OWNED_FIELDS:
        if key not in agent.data:
            continue
        value = as_written(nodes[key][1], agent.data[key])
        if key == 'contributors' and value is None:  # `contributors:` alone, as this script once wrote an empty list
            value = []
        if key == 'contributors' and isinstance(value, str):
            value = [c.strip() for c in value.split(',') if c.strip()]
        ok = all(isinstance(c, str) for c in value) if key == 'contributors' and isinstance(value, list) else isinstance(value, str)
        if not ok:
            raise review.FrontmatterError(f"frontmatter key {key!r} must be text" + (" or a list of text" if key == 'contributors' else ""))
        values[key] = value
    return agent, values


def owned_nodes(agent):
    """{owned key: (key node, value node)} from the whole frontmatter as the reviewer composes it, so a value is read
    in its mapping's context, never reparsed from its own lines. Raises review.FrontmatterError for flow frontmatter
    (`{name: N, author: A}`, on one line or several) and an explicit `?` key: fields not written as `key: value` on
    their own lines are never rewritten."""
    fm_lines = [line.rstrip('\r') for raw in agent.fields.values() for line in raw]
    top = review.yaml.compose(review.yaml_text(fm_lines), Loader=review._Loader)  # read_agent already loaded it
    nodes = {k.value: (k, v) for k, v in top.value if k.value in OWNED_FIELDS}
    if top.flow_style:
        raise review.FrontmatterError("the frontmatter is a flow mapping (`{...}`); write each field as `key: value` on its own line")
    for k, _ in top.value:  # `key: value` for every key: the colon follows it on its line (not an explicit `?` key)
        if not fm_lines[k.end_mark.line][k.end_mark.column:].lstrip().startswith(':'):
            raise review.FrontmatterError(f"cannot read the key on frontmatter line {k.start_mark.line + 1}; "
                                          "write every field as `key: value`")
    return nodes


def as_written(node, value):
    """A plain scalar YAML reads as something other than text (`author: 00123`, `2020-12-01`, `true`, `null`, a list
    item `- 42`) as the text written, so a handle keeps its spelling; text and an empty value (`author:`) as YAML read
    them."""
    def text(n, v):
        plain = isinstance(n, review.yaml.ScalarNode) and n.style is None and n.value != ''
        return n.value if plain and not isinstance(v, str) else v
    if isinstance(value, list):
        return [text(n, v) for n, v in zip(node.value, value)] if isinstance(node, review.yaml.SequenceNode) else value
    return text(node, value)


def value_end(key_node, node):
    """Lines from an owned field's key line to the first line after its value, from YAML's end mark (read with the
    final newline, as the reviewer reads it). Lines from there on are blank or comments: YAML reads them as no part
    of the value."""
    while isinstance(node, (review.yaml.SequenceNode, review.yaml.MappingNode)) and not node.flow_style and node.value:
        node = node.value[-1][1] if isinstance(node, review.yaml.MappingNode) else node.value[-1]
    return node.end_mark.line + (1 if node.end_mark.column else 0) - key_node.start_mark.line


def kept_lines(raw, nodes):
    """The lines a rewrite keeps after an owned field's new value: blank lines inside the old value, then every line
    after it as written (a comment introducing the next field, say). Raises review.FrontmatterError when a `#` appears
    anywhere from the key line to the value's end: whether it is a comment or text is YAML's call, and a rewrite must
    neither drop a comment nor turn text into one, so such a field is fixed by hand."""
    n = value_end(*nodes)
    if any('#' in line for line in raw[:n]):
        key = raw[0].split(':', 1)[0].strip().strip('\'"')
        raise review.FrontmatterError(f"frontmatter key {key!r} has a '#' in its value or a comment on its lines; "
                                      "move the comment to its own line after the value, or fix the value by hand")
    return [line for line in raw[1:n] if not line.strip()] + raw[n:]


def owned_lines(key, value, eol):
    """A field's new lines; contributors are written as a two-space block list of quoted names, as the repo writes
    them."""
    if key != 'contributors':
        return [f'{key}: {yaml_scalar(value)}{eol}']
    return [f'{key}:{eol}'] + [f'  - {yaml_scalar(c, plain=False)}{eol}' for c in value]


def build_content(content, agent, old, new):
    """Rewrite only the owned fields whose value changed, in place (new ones go before the closing `---`). Every other
    byte of the file, including line endings, stays as written: review hashes cover it. Raises
    review.FrontmatterError unless the result reads back with only those values changed and the same review hash."""
    fields, nodes = agent.fields, owned_nodes(agent)
    lines = content.split('\n')
    eol = '\r' if lines[0].endswith('\r') else ''
    end = 1 + sum(len(raw) for raw in fields.values())  # index of the closing `---`
    frontmatter = []
    for key, raw in fields.items():
        frontmatter += owned_lines(key, new[key], eol) + kept_lines(raw, nodes[key]) if key in new and new[key] != old.get(key) else raw
    for key in OWNED_FIELDS:
        if key in new and key not in fields:
            frontmatter += owned_lines(key, new[key], eol)
    out = '\n'.join(lines[:1] + frontmatter + lines[end:])
    after = parse_front_matter(out)  # a key line inside another value, an anchor used elsewhere, a duplicate key
    if (after is None or after[1] != new or review.content_hash(after[0]) != review.content_hash(agent)
            or {k: v for k, v in after[0].data.items() if k not in OWNED_FIELDS}
            != {k: v for k, v in agent.data.items() if k not in OWNED_FIELDS}):
        raise review.FrontmatterError("rewriting the metadata fields would change more than those fields; fix the frontmatter by hand")
    return out


# ---------------------------------------------------------------------------
# File processing
# ---------------------------------------------------------------------------

def read_text(filepath):
    """A file's text as written (line endings kept), or None when it is not UTF-8 and so cannot be an agent."""
    with open(filepath, 'rb') as f:
        return review.decode(f.read())


def process_file(filepath, incremental_since=None):
    """Add or update metadata on a single agent file. Returns True when it rewrote the file.

    If incremental_since is set, only merge in new contributors found
    since that commit (skips full author/contributor rescan).
    Raises review.FrontmatterError for frontmatter it will not rewrite.
    """
    content = read_text(filepath)
    parsed = parse_front_matter(content) if content is not None else None
    if parsed is None:
        print(f"  SKIP (not an agent definition): {os.path.relpath(filepath, REPO_ROOT)}")
        return False
    agent, old = parsed
    fm = dict(old)

    if incremental_since and 'author' in fm:
        # Incremental mode: only update contributors with new names
        new_contributors = get_contributors_since(filepath, incremental_since)
        if new_contributors:
            existing = set(fm.get('contributors', []))
            for c in new_contributors:
                handle = to_github_handle(c)
                if handle != fm['author']:
                    existing.add(handle)
            if existing != set(fm.get('contributors', [])):
                fm['contributors'] = sorted(existing)
    else:
        # Full mode: set all metadata fields
        author = get_original_author(filepath)
        author_handle = to_github_handle(author)
        contributor_handles = [h for h in map(to_github_handle, get_all_contributors(filepath)) if h != author_handle]

        if 'version' not in fm or fm['version'] == '1.0.0':
            fm['version'] = derive_version_from_history(filepath)
        fm.setdefault('author', author_handle)
        existing = set(fm.get('contributors', []))
        if contributor_handles and not existing.issuperset(contributor_handles):
            fm['contributors'] = sorted(existing | set(contributor_handles))
        fm.setdefault('source', get_source(filepath, author))

    # Always update division in case the file was moved
    fm['division'] = get_division(filepath)

    if fm == old:
        return False

    # build (and verify) the whole file before touching it, then replace it in one step: a failure leaves it as it was
    new_content = build_content(content, agent, old, fm)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(filepath), prefix='.add-metadata.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(new_content)
        os.chmod(tmp, stat.S_IMODE(os.stat(filepath).st_mode))
        os.replace(tmp, filepath)
    except BaseException:
        os.unlink(tmp)
        raise
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def uncommitted(files):
    """Scanned files (all regular files in HEAD) whose owned metadata in the working tree differs from HEAD's copy. The
    push sends HEAD, so a rewrite counts as done only once it is committed: a retry before then finds nothing to write
    but still stops. HEAD's copy is read by object id: git precomposes a path it is given, which would miss a name
    committed decomposed."""
    head, pending = committed_regular_md(), []
    for filepath in files:
        rel = os.path.relpath(filepath, REPO_ROOT)
        text = read_text(filepath)
        here = parse_front_matter(text) if text is not None else None
        text = review.decode(review.blob(head[rel.replace(os.sep, '/')]))
        try:
            there = parse_front_matter(text) if text is not None else None
        except review.FrontmatterError:  # HEAD's copy is unreadable; the working tree's is fine, so it differs
            there = None
        if (here and here[1]) != (there and there[1]):
            pending.append(rel)
    return pending


def process_all(files, mode_of):
    """Process each file; return (paths rewritten, errors). One bad file does not stop the others."""
    written, errors = [], []
    for filepath in files:
        rel = os.path.relpath(filepath, REPO_ROOT)
        try:
            if process_file(filepath, incremental_since=mode_of(filepath)):
                written.append(rel)
                print(f"  Updated: {rel}")
        except review.FrontmatterError as exc:
            errors.append(f"{rel}: {exc}")
    return written, errors


def main():
    full_mode = '--full' in sys.argv
    fail_on_write = '--fail-on-write' in sys.argv  # the pre-push hook: a rewrite stops the push until it is committed
    review_ignores()  # a bad .agent-review-ignore stops every scan, even one with nothing to select

    head_sha = get_head_sha()
    cursor_sha = read_cursor()
    if cursor_sha and subprocess.run(['git', 'cat-file', '-e', cursor_sha + '^{commit}'], cwd=REPO_ROOT,
                                     capture_output=True).returncode != 0:
        print(f"Cursor commit {cursor_sha[:12]} is no longer in this repository (pruned?) — running full scan...")
        cursor_sha = None

    if full_mode or not cursor_sha:
        if full_mode:
            print("Running full metadata scan (--full flag)...")
        else:
            print("No .metadata-scan-cursor found — running full scan...")
        files = get_all_agent_files()
        written, errors = process_all(files, lambda _: None)
    else:
        print(f"Incremental scan since {cursor_sha[:12]}...")
        # New files get a full scan, changed files get incremental
        new_files = set(get_new_agent_files(cursor_sha))
        files = sorted(set(get_changed_agent_files(cursor_sha)) | new_files)
        written, errors = process_all(files, lambda f: None if f in new_files else cursor_sha)

    if errors:
        # The cursor stays put so the next run retries these files.
        if written:
            print("\nadd-metadata: metadata updated, commit these:\n  " + "\n  ".join(written), file=sys.stderr)
        print("\nadd-metadata: frontmatter this script will not rewrite, fix these by hand (cursor not advanced):\n  "
              + "\n  ".join(errors), file=sys.stderr)
        sys.exit(1)
    print(f"\nDone! Updated {len(written)}/{len(files)} agent files.")
    pending = sorted(set(written) | set(uncommitted(files)))
    if pending:
        # not committed yet: the next run scans the same range again (the rewrite is idempotent)
        print("Cursor not advanced: commit the updated files, then run again.")
        if fail_on_write:
            print("add-metadata: metadata updated, commit these:\n  " + "\n  ".join(pending), file=sys.stderr)
            sys.exit(1)
        return
    write_cursor(head_sha)
    print(f"Cursor saved: {head_sha[:12]}")


if __name__ == '__main__':
    main()
