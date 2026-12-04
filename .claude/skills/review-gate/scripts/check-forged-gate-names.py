#!/usr/bin/env python3
"""Detect a forged required check: a PR-controlled Actions job that borrows a protected check name.

Required checks are matched by NAME (plus the GitHub Actions app id), and a same-repo PR runs the
workflows in its own head. So a PR can add a job named exactly like a required check, with
`run: true`, and Actions publishes a success under that name.

A legitimate result for a protected name comes from one pinned trusted workflow (path + event):
that workflow's job IS the required check. A run published through the Checks API (details_url
`.../runs/<id>`, no `/actions/`) is not flagged (see KNOWN LIMIT). Any other Actions-job check run
bearing a protected name is forged.

This is DETECTION, not prevention: the forged success still sits beside our result. The
unforgeable fix is a required workflow or a distinct publisher app (plan `plans/2026-11-16-unforgeable-required-checks.md` in the aec repo; copies of this
script elsewhere do not carry it).
It exists so the guard, and the merge step of whoever merges, fail loudly instead of trusting a name.

KNOWN LIMIT: a PR workflow with `checks: write` can also POST the name straight to the Checks API. That
check run has no job URL and is not flagged: older guards published their result that way, so an API run
cannot be told apart from a legacy legitimate one; reruns and `edited` events legitimately add same-name runs too. Only
provenance (required workflow or a distinct publisher app) closes it. Pinned by
test_api_published_guard_check_is_not_forged_known_limit.

SCOPE: the only invoker in this repo is main-via-staging.yml, which runs for PRs into main. PRs into other
branches are covered only by the merger's merge-time run of this script; review-gate.yml invoking it is plan step S5 (in the aec repo plan named above).

TIMING: the guard workflow runs this once. A PR job that publishes its forged name after that scan is
not seen by it, so whoever merges runs this again immediately before the merge.

Usage (filter=all: the default lists only the latest run per name and can hide an earlier same-name one):
  set -o pipefail; gh api "repos/$REPO/commits/$SHA/check-runs?per_page=100&filter=all" --paginate | \
    REPO=$REPO python3 scripts/check-forged-gate-names.py
`pipefail` is required: a failed or truncated listing must not reach this script as empty input.
Exit 0: none forged. Exit 1: forged names listed on stderr. Exit 2: could not evaluate (fails closed).
"""
import json
import os
import re
import subprocess
import sys

# name -> allowed (workflow path, event) pairs for an Actions-job check run bearing that name.
# An empty set means no Actions job may use the name: only the Checks API publishes it.
PROTECTED = {
    "PRs into main must come from staging": {(".github/workflows/main-via-staging.yml", "pull_request_target")},
    "Review Gate": {(".github/workflows/review-gate.yml", "pull_request_target")},
}
# A repo's own trusted check names are opt-in, never part of the shared map above: set EXTRA_PROTECTED_CHECKS to a JSON
# object {check name: [[workflow path, event], ...]} in the step that runs this script. Names match exactly. An entry
# can only add a name; one that redefines a name above, or does not parse, fails closed (exit 2).
EXTRA_ENV = "EXTRA_PROTECTED_CHECKS"
_JOB_URL = re.compile(r"/actions/runs/(\d+)/job/")


def job_run_id(check_run):
    """Return the workflow run id when this check run was created by an Actions job, else None."""
    for key in ("details_url", "html_url"):
        match = _JOB_URL.search(check_run.get(key) or "")
        if match:
            return match.group(1)
    return None


def forged(check_runs, run_lookup, protected=None):
    """Names/ids of check runs created by an untrusted Actions job under a protected name.

    run_lookup(run_id) -> (workflow path, event); it may raise, which propagates (fail closed).
    """
    protected = PROTECTED if protected is None else protected
    found = []
    for check_run in check_runs:
        name = check_run.get("name")
        if name not in protected:
            continue
        run_id = job_run_id(check_run)
        if run_id is None:
            continue
        if run_lookup(run_id) not in protected[name]:
            found.append((name, check_run.get("html_url") or run_id))
    return found


def _gh_run_lookup(repo):
    def lookup(run_id):
        out = subprocess.run(
            ["gh", "api", f"repos/{repo}/actions/runs/{run_id}", "--jq", "[.path,.event]|@tsv"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        path, event = out.split("\t")
        # Required/reusable workflow runs report `path@ref`; compare the file path only.
        return path.split("@", 1)[0], event

    return lookup


def _load_check_runs(text):
    """`gh api --paginate` concatenates one JSON object per page."""
    decoder, index, runs, totals = json.JSONDecoder(), 0, [], set()
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        page, index = decoder.raw_decode(text, index)
        page_runs = page["check_runs"]
        # Every entry must look like a check run, or a nonempty but garbage listing would pass as "evaluated".
        if not isinstance(page_runs, list) or not all(
            isinstance(run, dict) and isinstance(run.get("name"), str) for run in page_runs
        ):
            raise ValueError("check_runs holds an entry that is not a named check run")
        runs.extend(page_runs)
        # The API sends total_count on every page; missing, bool, float or negative is not a listing we trust.
        total = page.get("total_count")
        if type(total) is not int or total < 0:
            raise ValueError(f"page total_count is not a nonnegative integer: {total!r}")
        totals.add(total)
    # Fail closed: a head always has check runs by merge time (the guard's own, at least), so
    # empty input (a caller without pipefail, a silent `gh api`) or zero runs is not "no forgery".
    if not runs:
        raise ValueError("input contains no check runs")
    # A truncated listing (an omitted page could hold the forged run) is not an evaluated one.
    if totals != {len(runs)}:
        raise ValueError(f"listing holds {len(runs)} check runs but total_count says {sorted(totals)}")
    return runs


def _no_duplicate_keys(pairs):
    """json.loads keeps the last of two equal keys; a repeated name would silently swap its pinned workflow."""
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError(f"{EXTRA_ENV} repeats a key")
    return dict(pairs)


def protected_from_env(raw):
    """PROTECTED plus the repo's opt-in names from EXTRA_PROTECTED_CHECKS (raw JSON text; None means not set).

    Set but empty is a misconfigured opt-in (an unset workflow variable renders empty), so it fails closed.
    """
    if raw is None:
        return PROTECTED
    # Non-UTF-8 env bytes arrive as surrogate escapes, and a JSON \\udcff escape decodes to one; a pin built
    # from either can never match a real check name, so the raw text and every decoded string must be UTF-8.
    raw.encode("utf-8")
    extra = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    if not isinstance(extra, dict) or not extra:
        raise ValueError(f"{EXTRA_ENV} must be a non-empty JSON object")
    merged = dict(PROTECTED)
    for name, pairs in extra.items():
        name.encode("utf-8")
        if not name.strip():
            raise ValueError(f"{EXTRA_ENV} has a blank check name")
        if name in PROTECTED:
            raise ValueError(f"{EXTRA_ENV} cannot redefine {name!r}")
        if not isinstance(pairs, list) or not pairs or not all(
            isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x for x in pair) for pair in pairs
        ):
            raise ValueError(f"{EXTRA_ENV}[{name!r}] must be a non-empty list of [workflow path, event] pairs")
        for pair in pairs:
            for part in pair:
                part.encode("utf-8")
        merged[name] = {tuple(pair) for pair in pairs}
    return merged


def main():
    repo = os.environ.get("REPO")
    if not repo:
        print("::error::REPO is required", file=sys.stderr)
        return 2
    try:
        protected = protected_from_env(os.environ.get(EXTRA_ENV))
        bad = forged(_load_check_runs(sys.stdin.read()), _gh_run_lookup(repo), protected)
    except (ValueError, KeyError, TypeError, RecursionError, subprocess.CalledProcessError) as exc:
        print(f"::error::could not evaluate check runs, failing closed: {exc}", file=sys.stderr)
        return 2
    for name, where in bad:
        print(f"::error::forged check '{name}' from an untrusted Actions job: {where}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
