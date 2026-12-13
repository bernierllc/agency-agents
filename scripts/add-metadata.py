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
METADATA_COMMIT = 'chore: update agent metadata (pre-push hook)'  # the subject scripts/hooks/pre-push commits with
# the hook's own metadata commits are not edits to an agent: counting them would credit the pusher and bump versions
NOT_METADATA_COMMITS = ('--invert-grep', '--fixed-strings', f'--grep={METADATA_COMMIT}')
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'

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
    return [p.decode('utf-8') for p in out.split(b'\0') if p]


def tracked_regular_md():
    """Tracked .md files that are regular files: a symlink is never opened, so a scan cannot rewrite its target."""
    out = subprocess.run(['git', 'ls-files', '-s', '-z', '--', '*.md'], capture_output=True, cwd=REPO_ROOT, check=True).stdout
    entries = (e.decode('utf-8').split('\t', 1) for e in out.split(b'\0') if e)
    return {path for info, path in entries if info.split()[0] in ('100644', '100755')}


def agent_files(paths):
    regular = tracked_regular_md()
    full = (os.path.join(REPO_ROOT, p) for p in paths if p in regular)
    # isfile: tracked but deleted in the working tree is skipped; a link in any component (a file replaced by one, or
    # a directory link) would send the write outside the tracked file
    return sorted(f for f in full if is_agent_file(f) and os.path.isfile(f) and not through_link(f))


def through_link(filepath):
    parts = os.path.relpath(filepath, REPO_ROOT).split(os.sep)
    return any(os.path.islink(os.path.join(REPO_ROOT, *parts[:i])) for i in range(1, len(parts) + 1))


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
    top_dir = rel.split(os.sep)[0]
    return top_dir not in SKIP_DIRS and not top_dir.startswith('.')


def get_all_agent_files():
    """Every tracked agent .md file (is_agent_file skips docs and dot-directories)."""
    return agent_files(tracked_regular_md())


# ---------------------------------------------------------------------------
# Git metadata helpers
# ---------------------------------------------------------------------------

def get_original_author(filepath):
    """Get the original author of a file from git log."""
    rel = os.path.relpath(filepath, REPO_ROOT)
    result = subprocess.run(
        ['git', 'log', '--diff-filter=A', '--format=%an', '--', rel],
        capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    authors = result.stdout.strip().split('\n')
    return authors[-1] if authors and authors[-1] else 'Unknown'


def get_all_contributors(filepath):
    """Get all unique contributors to a file."""
    rel = os.path.relpath(filepath, REPO_ROOT)
    result = subprocess.run(
        ['git', 'log', '--format=%an', *NOT_METADATA_COMMITS, '--', rel],
        capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    names = result.stdout.strip().split('\n')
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
    rel = os.path.relpath(filepath, REPO_ROOT)
    result = subprocess.run(
        ['git', 'log', f'{since_sha}..HEAD', '--format=%an', *NOT_METADATA_COMMITS, '--', rel],
        capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    names = result.stdout.strip().split('\n')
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
    rel = os.path.relpath(filepath, REPO_ROOT)

    # Get commit SHAs oldest-first (reverse) that touched this file
    result = subprocess.run(
        # the pre-push hook's own metadata commits are not edits to the agent; counting them would bump on every run
        ['git', 'log', '--format=%H', '--reverse', *NOT_METADATA_COMMITS, '--', rel],
        capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    shas = [s.strip() for s in result.stdout.strip().split('\n') if s.strip()]

    if len(shas) <= 1:
        return '1.0.0'

    major, minor, patch = 1, 0, 0

    for sha in shas[1:]:
        parent = subprocess.run(['git', 'rev-parse', '--verify', '-q', f'{sha}^'], capture_output=True, text=True,
                                cwd=REPO_ROOT).stdout.strip() or EMPTY_TREE  # a root commit diffs against nothing
        # Get the diff stat for this commit on this file
        stat_result = subprocess.run(
            ['git', 'diff', '--numstat', parent, sha, '--', rel],
            capture_output=True, text=True, cwd=REPO_ROOT, check=True
        )
        stat_line = stat_result.stdout.strip()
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

        # Get the commit subject for conventional commit hints
        msg_result = subprocess.run(
            ['git', 'log', '-1', '--format=%s', sha],
            capture_output=True, text=True, cwd=REPO_ROOT, check=True
        )
        subject = msg_result.stdout.strip().lower()

        # Get the file size at the previous commit for percentage calculation
        size_result = subprocess.run(
            ['git', 'show', f'{parent}:{rel}'],
            capture_output=True, text=True, cwd=REPO_ROOT  # absent when that commit deleted the file: counts as 1 line
        )
        prev_lines = len(size_result.stdout.split('\n')) if size_result.stdout else 1

        change_ratio = total_changed / max(prev_lines, 1)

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

OWNED_FIELDS = ('version', 'author', 'contributors', 'source', 'division')


def yaml_scalar(text, plain=True):
    """Write text as a one-line YAML scalar that reads back as this string; PyYAML picks the style (plain only when
    unambiguous). plain=False always quotes."""
    out = review.yaml.safe_dump(text, default_style=None if plain else '"', width=float('inf'), allow_unicode=True)
    out = out[:-len('\n...\n')] if out.endswith('\n...\n') else out[:-1]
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
    values = {}
    for key in OWNED_FIELDS:
        if key not in agent.data:
            continue
        value = agent.data[key]
        if key == 'contributors' and isinstance(value, str):
            value = [c.strip() for c in value.split(',') if c.strip()]
        ok = all(isinstance(c, str) for c in value) if key == 'contributors' and isinstance(value, list) else isinstance(value, str)
        if not ok:
            raise review.FrontmatterError(f"frontmatter key {key!r} must be text" + (" or a list of text" if key == 'contributors' else ""))
        values[key] = value
    return agent, values


def owned_lines(key, value, eol):
    if key == 'contributors':
        return [f'{key}:{eol}'] + [f'  - {yaml_scalar(c, plain=False)}{eol}' for c in value]  # quoted, as the repo writes them
    return [f'{key}: {yaml_scalar(value)}{eol}']


def build_content(content, agent, old, new):
    """Rewrite only the owned fields whose value changed, in place (new ones go before the closing `---`). Every other
    byte of the file, including line endings, stays as written: review hashes cover it. Raises
    review.FrontmatterError unless the result reads back with only those values changed and the same review hash."""
    fields = agent.fields
    lines = content.split('\n')
    eol = '\r' if lines[0].endswith('\r') else ''
    end = 1 + sum(len(raw) for raw in fields.values())  # index of the closing `---`
    frontmatter = []
    for key, raw in fields.items():
        frontmatter += owned_lines(key, new[key], eol) if key in new and new[key] != old.get(key) else raw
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

def was_agent_at(sha, filepath):
    rel = os.path.relpath(filepath, REPO_ROOT).replace(os.sep, '/')
    shown = subprocess.run(['git', 'show', f'{sha}:{rel}'], capture_output=True, cwd=REPO_ROOT)  # absent: added since
    return shown.returncode == 0 and review.read_agent_or_none(shown.stdout.decode('utf-8', 'replace')) is not None


def process_file(filepath, incremental_since=None, cursor_sha=None):
    """Add or update metadata on a single agent file. Returns True when it rewrote the file.

    If incremental_since is set, only merge in new contributors found
    since that commit (skips full author/contributor rescan).
    Raises review.FrontmatterError for frontmatter it will not rewrite.
    """
    with open(filepath, 'r', encoding='utf-8', newline='') as f:
        content = f.read()

    parsed = parse_front_matter(content)
    if parsed is None:
        if cursor_sha and was_agent_at(cursor_sha, filepath):
            raise review.FrontmatterError(f"was an agent definition at {cursor_sha[:12]} and no longer reads as one")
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

def cursor_is_commit(sha):
    return subprocess.run(['git', 'cat-file', '-e', f'{sha}^{{commit}}'], capture_output=True, cwd=REPO_ROOT).returncode == 0


def process_all(files, mode_of, cursor_sha=None):
    """Process each file; return (updated count, errors). One bad file does not stop the others."""
    count, errors = 0, []
    for filepath in files:
        rel = os.path.relpath(filepath, REPO_ROOT)
        try:
            if process_file(filepath, incremental_since=mode_of(filepath), cursor_sha=cursor_sha):
                count += 1
                print(f"  Updated: {rel}")
        except review.FrontmatterError as exc:
            errors.append(f"{rel}: {exc}")
    return count, errors


def main():
    full_mode = '--full' in sys.argv

    head_sha = get_head_sha()
    cursor_sha = read_cursor()
    if cursor_sha and not full_mode and not cursor_is_commit(cursor_sha):
        print(f"Cursor {cursor_sha[:12]} is not a commit in this repo — running full scan...")
        cursor_sha = None

    if full_mode or not cursor_sha:
        if full_mode:
            print("Running full metadata scan (--full flag)...")
        elif not os.path.exists(CURSOR_FILE):
            print("No .metadata-scan-cursor found — running full scan...")
        files = get_all_agent_files()
        count, errors = process_all(files, lambda _: None)
    else:
        print(f"Incremental scan since {cursor_sha[:12]}...")
        # New files get a full scan, changed files get incremental
        new_files = set(get_new_agent_files(cursor_sha))
        files = sorted(set(get_changed_agent_files(cursor_sha)) | new_files)
        count, errors = process_all(files, lambda f: None if f in new_files else cursor_sha, cursor_sha)

    if errors:
        # The cursor stays put so the next run retries these files.
        print("\nadd-metadata: frontmatter this script will not rewrite (cursor not advanced):\n  " + "\n  ".join(errors),
              file=sys.stderr)
        sys.exit(1)
    print(f"\nDone! Updated {count}/{len(files)} agent files.")
    if count:
        # The edits are not committed yet; the next run (after they are) rescans the same range, finds nothing to
        # change and only then moves the cursor, so a failed or abandoned metadata commit is never skipped.
        print("Cursor not moved: commit these edits, then run again.")
        return
    write_cursor(head_sha)
    print(f"Cursor saved: {head_sha[:12]}")


if __name__ == '__main__':
    main()
