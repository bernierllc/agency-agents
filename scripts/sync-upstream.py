#!/usr/bin/env python3
"""Sync agents from the upstream repo (msitarzewski/agency-agents) into this fork.

Why this exists: upstream syncs land here as squash merges, so `git merge
upstream/main` no longer has a useful merge base and git history in this repo
does not show who wrote upstream changes. This script works from the upstream
history directly instead:

  1. Reads the last synced upstream commit from .upstream-sync.json.
  2. Lists every file upstream changed between that commit and the upstream ref.
  3. New agent files: copied in with fork front matter (author and contributors
     taken from upstream git history, version derived from upstream history,
     source, division) and the fork's feedback-loop section.
  4. Changed files: three-way merged (base = last synced upstream commit,
     ours = this fork, theirs = upstream). Changed agents get a semver bump
     sized to the upstream change and any new upstream contributors.
  5. Deleted and renamed upstream files are reported, never applied.
  6. Writes the new sync point to .upstream-sync.json and a Markdown summary.

Usage:
    git remote add upstream https://github.com/msitarzewski/agency-agents.git  # once
    git fetch upstream main
    python3 scripts/sync-upstream.py                 # apply, using .upstream-sync.json
    python3 scripts/sync-upstream.py --dry-run       # report only
    python3 scripts/sync-upstream.py --base <sha>    # override the last synced commit
    python3 scripts/sync-upstream.py --summary sync-summary.md
    python3 scripts/sync-upstream.py --finalize      # after resolving conflicts: apply held-back bumps

Afterwards: resolve any conflicts it lists and run --finalize (conflicted
agents get their version and contributor updates only once resolved), run
`./scripts/test-convert-outputs.sh --update` to refresh the conversion manifest,
`./scripts/lint-agents.sh`, and review the diff.
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(REPO_ROOT, '.upstream-sync.json')
UPSTREAM_REPO = 'msitarzewski/agency-agents'

# Generated files: never merged, regenerate them after the sync instead.
GENERATED = {'scripts/convert-outputs.sha256'}

FEEDBACK_BEGIN = '<!-- feedback-loop:begin -->'


def load_add_metadata():
    """Reuse helpers and the handle map from scripts/add-metadata.py."""
    path = os.path.join(REPO_ROOT, 'scripts', 'add-metadata.py')
    spec = importlib.util.spec_from_file_location('add_metadata', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


meta = load_add_metadata()


def git(*args, check=True):
    r = subprocess.run(['git', *args], capture_output=True, text=True, cwd=REPO_ROOT)
    if check and r.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed:\n{r.stderr}")
    return r.stdout


def show(ref, path):
    r = subprocess.run(['git', 'show', f'{ref}:{path}'], capture_output=True, text=True, cwd=REPO_ROOT)
    return r.stdout if r.returncode == 0 else None


def upstream_mode(ref, path):
    """The git file mode of path at ref ('100644', '100755', ...), or None."""
    out = git('ls-tree', ref, '--', path).strip()
    return out.split()[0] if out else None


def apply_mode(local, mode):
    """Match a file's executable bit to a git mode, so synced scripts stay runnable."""
    if mode not in ('100644', '100755'):
        return
    cur = os.stat(local).st_mode
    want = (cur | 0o111) if mode == '100755' else (cur & ~0o111)
    if want != cur:
        os.chmod(local, want)


# Opening and closing markers only, with the labels merge3() writes: a bare
# "=======" line is also a Markdown heading underline, so it proves nothing.
CONFLICT_MARK = re.compile(r'(?m)^(<<<<<<< fork|>>>>>>> upstream)$')


def apply_pending(state, dry_run):
    """Apply the version and contributor updates held back for conflicted agents.

    A conflicted agent cannot take its metadata edits until its markers are
    resolved, but the sync point has already moved past its upstream change.
    The updates wait in .upstream-sync.json under "pending" and are applied on
    the next run (or --finalize) once the file has no conflict markers.
    Returns (applied, still_pending) lists of paths.
    """
    pending = state.get('pending', {})
    applied, waiting = [], []
    for path, item in sorted(pending.items()):
        local = os.path.join(REPO_ROOT, path)
        if not os.path.exists(local):
            waiting.append(path)
            continue
        with open(local, encoding='utf-8') as f:
            text = f.read()
        if CONFLICT_MARK.search(text):
            waiting.append(path)
            continue
        text = set_version(text, item['version'])
        text, _ = add_contributors(text, item.get('contributors', []))
        if not dry_run:
            with open(local, 'w', encoding='utf-8') as f:
                f.write(text)
        applied.append(path)
    if not dry_run:
        for path in applied:
            pending.pop(path, None)
        if pending:
            state['pending'] = pending
        else:
            state.pop('pending', None)
    return applied, waiting


def write_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)
        f.write('\n')


def is_agent_path(path):
    return meta.is_agent_file(os.path.join(REPO_ROOT, path)) and '/' in path


# ---------------------------------------------------------------------------
# Upstream history
# ---------------------------------------------------------------------------

def upstream_authors(ref, path, since=None):
    """Unique non-merge commit authors of path in upstream, oldest first."""
    rng = f'{since}..{ref}' if since else ref
    out = git('log', '--no-merges', '--reverse', '--format=%an', rng, '--', path)
    seen, names = set(), []
    for n in (x.strip() for x in out.split('\n')):
        if n and n not in seen:
            seen.add(n)
            names.append(n)
    return names


def upstream_creator(ref, path):
    out = git('log', '--diff-filter=A', '--format=%an', ref, '--', path).strip().split('\n')
    return out[-1].strip() if out and out[-1].strip() else 'Unknown'


def commit_subjects(ref, path, since):
    return git('log', '--no-merges', '--format=%s', f'{since}..{ref}', '--', path).lower()


def body_of(text):
    if text.startswith('---'):
        end = text.find('\n---', 3)
        if end != -1:
            text = text[end + 4:]
    return text


def bump_kind(old_text, new_text, subjects):
    """Size an upstream change with the same rules as add-metadata.py."""
    old_lines = body_of(old_text).split('\n')
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, 'a'), os.path.join(d, 'b')
        open(a, 'w', encoding='utf-8').write(body_of(old_text))
        open(b, 'w', encoding='utf-8').write(body_of(new_text))
        r = subprocess.run(['git', 'diff', '--no-index', '--numstat', a, b],
                           capture_output=True, text=True)
    added = deleted = 0
    for line in r.stdout.strip().split('\n'):
        parts = line.split('\t')
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            added, deleted = int(parts[0]), int(parts[1])
    total = added + deleted
    ratio = total / max(len(old_lines), 1)
    if ratio > 0.6 or 'rewrite' in subjects:
        return 'major', total
    # Keyword hints count only for commits not typed as fixes or chores, so
    # "fix(x): add the missing field" stays a patch when the change is small.
    hinted = [s for s in subjects.split('\n')
              if not re.match(r'^(fix|docs|chore|style|test|refactor)\b', s.strip())]
    if total > 20 or ratio > 0.15 or any(re.search(r'\b(feat|add|enhance|new)\b', s) for s in hinted):
        return 'minor', total
    return 'patch', total


def bump(version, kind):
    m = re.match(r'^\s*"?(\d+)\.(\d+)\.(\d+)"?\s*$', version or '')
    major, minor, patch = (int(x) for x in m.groups()) if m else (1, 0, 0)
    if kind == 'major':
        return f'{major + 1}.0.0'
    if kind == 'minor':
        return f'{major}.{minor + 1}.0'
    return f'{major}.{minor}.{patch + 1}'


# ---------------------------------------------------------------------------
# Front matter edits (targeted, so unrelated lines stay byte-for-byte)
# ---------------------------------------------------------------------------

def split_fm(text):
    if not text.startswith('---'):
        return None, text
    end = text.find('\n---', 3)
    if end == -1:
        return None, text
    return text[:end + 4], text[end + 4:]


def set_version(text, version):
    fm, rest = split_fm(text)
    if fm is None:
        return text
    if re.search(r'(?m)^version:', fm):
        fm = re.sub(r'(?m)^version:.*$', f'version: {version}', fm, count=1)
    else:
        fm = re.sub(r'(?m)^(description:.*)$', rf'\1\nversion: {version}', fm, count=1)
    return fm + rest


def add_contributors(text, handles):
    """Add handles to the contributors list; returns (text, added)."""
    fm, rest = split_fm(text)
    if fm is None or not handles:
        return text, []
    parsed, _, _ = meta.parse_front_matter(text)
    author = parsed.get('author', '')
    existing = meta.parse_contributors_field(parsed['contributors']) if parsed.get('contributors') else []
    new = [h for h in handles if h != author and h not in existing]
    if not new:
        return text, []
    block = 'contributors:\n' + ''.join(f'  - "{h}"\n' for h in existing + new)
    if re.search(r'(?m)^contributors:', fm):
        fm = re.sub(r'(?ms)^contributors:.*?(?=^\S)', block, fm, count=1)
    else:
        fm = re.sub(r'(?m)^(author:.*\n)', lambda m: m.group(1) + block, fm, count=1)
    return fm + rest, new


# ---------------------------------------------------------------------------
# New agents
# ---------------------------------------------------------------------------

FEEDBACK_TEMPLATE = """
<!-- feedback-loop:begin -->
## Feedback

If the `feedback-loop` skill is installed, use it to improve this agent over time:

- When this agent's own instructions cause rework, a wrong default, a missed case or a needless
  pause, log it as it happens: subject `agent:{name}`, with the phase or section at fault and the
  concrete fix to these instructions.
- At the end of a run, check `agent:{name}`; if a review is due, make the feedback-loop offer.

If `feedback-loop` is not installed, ignore this section.
<!-- feedback-loop:end -->
"""


def upstream_version(ref, path):
    """Derive a version from upstream history, as add-metadata.py does for local history."""
    shas = [s for s in git('log', '--no-merges', '--reverse', '--format=%H', ref, '--', path).split('\n') if s]
    major, minor, patch = 1, 0, 0
    for prev, cur in zip(shas, shas[1:]):
        old, new = show(prev, path), show(cur, path)
        if old is None or new is None:
            continue
        subj = git('log', '-1', '--format=%s', cur).lower()
        kind, _ = bump_kind(old, new, subj)
        if kind == 'major':
            major, minor, patch = major + 1, 0, 0
        elif kind == 'minor':
            minor, patch = minor + 1, 0
        else:
            patch += 1
    return f'{major}.{minor}.{patch}'


def build_new_agent(ref, path):
    text = show(ref, path)
    fm, body, had = meta.parse_front_matter(text)
    creator = upstream_creator(ref, path)
    author = meta.to_github_handle(creator)
    contributors = [meta.to_github_handle(n) for n in upstream_authors(ref, path) if n != creator]
    contributors = [c for c in dict.fromkeys(contributors) if c != author]
    fm['version'] = upstream_version(ref, path)
    fm['author'] = author
    if contributors:
        fm['contributors'] = contributors
    fm['source'] = UPSTREAM_REPO
    fm['division'] = path.split('/')[0]
    out = meta.build_front_matter(fm) + '\n\n' + body.rstrip('\n') + '\n'
    if FEEDBACK_BEGIN not in out:
        out += FEEDBACK_TEMPLATE.format(name=os.path.splitext(os.path.basename(path))[0])
    unknown = [n for n in [creator] + upstream_authors(ref, path) if n not in meta.GITHUB_HANDLES]
    return out, fm, sorted(set(unknown))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def merge3(ours, base, theirs):
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, content in (('ours', ours), ('base', base), ('theirs', theirs)):
            p = os.path.join(d, name)
            with open(p, 'w', encoding='utf-8') as f:
                f.write(content)
            paths.append(p)
        r = subprocess.run(['git', 'merge-file', '-p', '-L', 'fork', '-L', 'last-sync', '-L', 'upstream', *paths],
                           capture_output=True, text=True)
    if r.returncode < 0:
        sys.exit('git merge-file failed')
    return r.stdout, r.returncode  # returncode = number of conflicts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--upstream-ref', default='upstream/main')
    ap.add_argument('--base', help='last synced upstream commit (default: from .upstream-sync.json)')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--summary', help='write a Markdown summary to this path')
    ap.add_argument('--finalize', action='store_true',
                    help='only apply version/contributor updates held back for resolved conflicts')
    args = ap.parse_args()

    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding='utf-8') as f:
            state = json.load(f)
    # Metadata held back by an earlier run's conflicts goes in first, so a
    # resolved agent never skips its bump.
    applied, waiting = apply_pending(state, args.dry_run)
    if applied or waiting or args.finalize:
        for p in applied:
            print(f'Applied held-back version/contributors: {p}')
        for p in waiting:
            print(f'Still has conflict markers, metadata held back: {p}')
        if not args.dry_run and (applied or args.finalize):
            write_state(state)
    if args.finalize:
        return 1 if waiting else 0

    base = args.base or state.get('commit')
    if not base:
        sys.exit('No sync point: pass --base <upstream sha> (the upstream commit last synced into this fork).')
    ref = args.upstream_ref
    head = git('rev-parse', ref).strip()
    git('cat-file', '-e', base + '^{commit}')

    rows = git('diff', '--name-status', '-M', base, ref).strip().split('\n')
    new_agents, changed, other, conflicts, skipped, unknown = [], [], [], [], [], set()
    pending_meta = {}
    # Agents whose earlier conflict is still unresolved: later upstream changes
    # stack onto their held-back version and credits instead of replacing them.
    still_pending = state.get('pending', {})

    for row in filter(None, rows):
        parts = row.split('\t')
        status, path = parts[0], parts[-1]
        local = os.path.join(REPO_ROOT, path)
        if path in GENERATED:
            skipped.append((path, 'generated file: regenerate after the sync'))
            continue
        if status.startswith('R'):
            skipped.append((path, f'renamed upstream from {parts[1]}: apply by hand'))
            continue
        if status == 'D':
            skipped.append((path, 'deleted upstream: left in place, decide by hand'))
            continue
        if status == 'A':
            if os.path.exists(local):
                status = 'M'  # already here (e.g. added by hand); merge instead
            elif is_agent_path(path):
                content, fm, unk = build_new_agent(ref, path)
                unknown.update(unk)
                new_agents.append({'path': path, 'name': fm.get('name', path), 'author': fm['author'],
                                   'contributors': fm.get('contributors', []), 'version': fm['version']})
                if not args.dry_run:
                    os.makedirs(os.path.dirname(local), exist_ok=True)
                    with open(local, 'w', encoding='utf-8') as f:
                        f.write(content)
                    apply_mode(local, upstream_mode(ref, path))
                continue
            else:
                other.append((path, 'added'))
                if not args.dry_run:
                    os.makedirs(os.path.dirname(local) or REPO_ROOT, exist_ok=True)
                    with open(local, 'w', encoding='utf-8') as f:
                        f.write(show(ref, path))
                    apply_mode(local, upstream_mode(ref, path))
                continue
        # Modified upstream
        if not os.path.exists(local):
            skipped.append((path, 'changed upstream but missing here (moved or removed in the fork)'))
            continue
        with open(local, encoding='utf-8') as f:
            ours = f.read()
        base_text, theirs = show(base, path) or '', show(ref, path)
        merged, n_conf = merge3(ours, base_text, theirs)
        if n_conf:
            conflicts.append((path, n_conf))
        if is_agent_path(path):
            parsed, _, _ = meta.parse_front_matter(ours)
            prev = still_pending.get(path)
            old_v = prev['version'] if prev else parsed.get('version', '1.0.0').strip('"')
            kind, lines = bump_kind(base_text, theirs, commit_subjects(ref, path, base))
            new_v = bump(old_v, kind)
            names = upstream_authors(ref, path, since=base)
            unknown.update(n for n in names if n not in meta.GITHUB_HANDLES)
            handles = list(dict.fromkeys(meta.to_github_handle(n) for n in names))
            if not n_conf and not prev:
                merged = set_version(merged, new_v)
                merged, added = add_contributors(merged, handles)
            else:
                added = handles
                held = (prev or {}).get('contributors', [])
                pending_meta[path] = {'version': new_v,
                                      'contributors': list(dict.fromkeys(held + handles))}
            changed.append({'path': path, 'name': parsed.get('name', path), 'old': old_v, 'new': new_v,
                            'kind': kind, 'lines': lines, 'contributors': added, 'conflict': bool(n_conf),
                            'commits': git('log', '--no-merges', '--format=%h %s (%an)', f'{base}..{ref}',
                                           '--', path).strip().split('\n')})
        else:
            other.append((path, 'merged' + (' (CONFLICT)' if n_conf else '')))
        if not args.dry_run:
            with open(local, 'w', encoding='utf-8') as f:
                f.write(merged)
            # Follow an upstream mode change (e.g. a script made executable).
            old_mode, new_mode = upstream_mode(base, path), upstream_mode(ref, path)
            if new_mode and new_mode != old_mode:
                apply_mode(local, new_mode)

    if not args.dry_run:
        pending = dict(state.get('pending', {}), **pending_meta)
        state = {'upstream': UPSTREAM_REPO, 'commit': head,
                 'synced_at': datetime.date.today().isoformat(), 'previous': base}
        if pending:
            state['pending'] = pending
        write_state(state)

    lines = [f'## Upstream sync: `{base[:7]}` → `{head[:7]}` ({UPSTREAM_REPO})', '']
    lines.append(f'### New agents ({len(new_agents)})')
    for a in new_agents:
        c = f"; contributors: {', '.join(a['contributors'])}" if a['contributors'] else ''
        lines.append(f"- `{a['path']}` — {a['name']} v{a['version']}, author **{a['author']}**{c}")
    if not new_agents:
        lines.append('- None')
    lines += ['', f'### Changed agents ({len(changed)})']
    for a in changed:
        flag = ' **CONFLICT**' if a['conflict'] else ''
        c = f"; new contributors: {', '.join(a['contributors'])}" if a['contributors'] else ''
        lines.append(f"- `{a['path']}` — {a['name']}: {a['old']} → {a['new']} ({a['kind']}, "
                     f"{a['lines']} upstream lines){c}{flag}")
        for cm in a['commits']:
            if cm:
                lines.append(f'  - upstream {cm}')
    if not changed:
        lines.append('- None')
    lines += ['', f'### Other files ({len(other)})'] + [f'- `{p}` — {s}' for p, s in other]
    if skipped:
        lines += ['', '### Not applied'] + [f'- `{p}` — {s}' for p, s in skipped]
    if conflicts:
        lines += ['', '### Conflicts to resolve'] + [f'- `{p}` ({n})' for p, n in conflicts]
    if pending_meta:
        lines += ['', 'Version and contributor updates for conflicted agents are held in '
                      '`.upstream-sync.json`. Resolve the markers, then run '
                      '`python3 scripts/sync-upstream.py --finalize` to apply them.']
    if unknown:
        lines += ['', '### Git names with no GitHub handle in add-metadata.py (credited by name)']
        lines += [f'- {n}' for n in sorted(unknown)]
    summary = '\n'.join(lines) + '\n'
    print(summary)
    if args.summary:
        with open(args.summary, 'w', encoding='utf-8') as f:
            f.write(summary)
    return 1 if conflicts or pending_meta else 0


if __name__ == '__main__':
    sys.exit(main())
